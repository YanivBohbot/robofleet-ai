import {
  FakeMissionCommands,
  FakeMissionRobots,
  InMemoryMissionRepository,
} from '../../../../test/fakes/missions';
import {
  MissionRefusedError,
  MissionUnavailableError,
  NotConfirmedError,
  NotFoundError,
  RobotBusyError,
} from '../domain/errors';
import type { Mission, MissionState } from '../domain/mission';
import { MissionReportsService } from './mission-reports.service';
import { MissionService } from './mission.service';
import type { RobotAnswer } from './ports';

const ROBOT = 'rbt-sim-amr-0001';
const OPERATOR = '11111111-1111-4111-8111-111111111111';
const NOW = new Date('2026-12-28T10:00:00.000Z');
const REQUEST = { robotId: ROBOT, target: { xM: 30, yM: 20 }, requestedBy: OPERATOR };

function setup() {
  const repository = new InMemoryMissionRepository();
  const robots = new FakeMissionRobots();
  const commands = new FakeMissionCommands();
  const logger = { warn: jest.fn(), error: jest.fn() };
  const service = new MissionService(repository, robots, commands, logger, () => NOW);
  const reports = new MissionReportsService(repository, logger, () => NOW);
  const onlyRow = () => {
    expect(repository.rows.size).toBe(1);
    return [...repository.rows.values()][0];
  };
  /** Stores a mission in this state, without any command. */
  const existing = async (state: MissionState): Promise<Mission> => {
    const mission: Mission = {
      missionId: '0193b0a0-0000-7000-8000-0000000000aa',
      robotId: ROBOT,
      target: REQUEST.target,
      state,
      failureReason: null,
      requestedBy: OPERATOR,
      createdAt: NOW,
      startedAt: null,
      endedAt: null,
    };
    await repository.create(mission);
    return mission;
  };
  return { service, reports, repository, robots, commands, logger, onlyRow, existing };
}

describe('MissionService.create', () => {
  it('stores the mission, starts it, and returns it IN_PROGRESS', async () => {
    const { service, commands, onlyRow } = setup();

    const mission = await service.create(REQUEST);

    expect(mission).toEqual({
      missionId: expect.any(String) as string,
      robotId: ROBOT,
      target: { xM: 30, yM: 20 },
      state: 'IN_PROGRESS',
      failureReason: null,
      requestedBy: OPERATOR,
      createdAt: NOW,
      startedAt: NOW,
      endedAt: null,
    });
    expect(onlyRow()).toEqual(mission);
    expect(commands.sent).toEqual([['start', mission.missionId]]);
  });

  it('leaves the mission ASSIGNED when the robot did not confirm', async () => {
    const { service, commands } = setup();
    commands.answer = { result: 'NOT_CONFIRMED' };

    expect(await service.create(REQUEST)).toMatchObject({ state: 'ASSIGNED', startedAt: null });
  });

  it.each<[RobotAnswer, string, new (message: string) => Error, string]>([
    [
      { result: 'REJECTED', reason: 'outside_warehouse' },
      'outside_warehouse',
      MissionRefusedError,
      'outside the warehouse',
    ],
    [{ result: 'REJECTED', reason: 'low_battery' }, 'low_battery', MissionRefusedError, 'battery'],
    [
      { result: 'REJECTED', reason: 'manual_control_active' },
      'manual_control_active',
      MissionRefusedError,
      'someone is driving it by hand',
    ],
    // Answers that make no sense for a start: the API has no such reason.
    [
      { result: 'REJECTED', reason: 'unknown_mission' },
      'invalid_command',
      MissionRefusedError,
      'refused',
    ],
    [{ result: 'REJECTED', reason: null }, 'invalid_command', MissionRefusedError, 'refused'],
    [{ result: 'NOT_CONNECTED' }, 'not_connected', MissionUnavailableError, 'not connected'],
    [{ result: 'SUPERSEDED' }, 'emergency_stop', MissionRefusedError, 'emergency stop'],
    [{ result: 'NOT_STORED' }, 'not_connected', MissionUnavailableError, 'not sent'],
  ])('%j: FAILED %s', async (answer, failureReason, errorType, message) => {
    const { service, commands, onlyRow } = setup();
    commands.answer = answer;

    const creation = service.create(REQUEST);

    await expect(creation).rejects.toBeInstanceOf(errorType);
    await expect(creation).rejects.toThrow(message);
    expect(onlyRow()).toMatchObject({ state: 'FAILED', failureReason, endedAt: NOW });
  });

  it('refuses an unknown robot and a robot that is not ready, without a command', async () => {
    const { service, robots, commands, repository } = setup();
    robots.live = {
      connectivity: 'ONLINE',
      operationalStatus: 'IDLE',
      charging: false,
      batteryPercentage: 10,
    };
    await expect(service.create(REQUEST)).rejects.toThrow('battery is too low');

    robots.registered = null;
    await expect(service.create(REQUEST)).rejects.toBeInstanceOf(NotFoundError);

    expect(commands.sent).toEqual([]);
    expect(repository.rows.size).toBe(0);
  });

  it('does not start a mission without the live state or the database', async () => {
    const { service, robots, commands, repository } = setup();
    const live = robots.live;
    robots.live = new MissionUnavailableError('no live state');
    await expect(service.create(REQUEST)).rejects.toBeInstanceOf(MissionUnavailableError);

    robots.live = live;
    repository.isDown = true;
    await expect(service.create(REQUEST)).rejects.toBeInstanceOf(MissionUnavailableError);

    expect(commands.sent).toEqual([]);
  });

  it.each(['findRegistered', 'readLive'] as const)(
    'does not start a mission when a stop was requested during %s',
    async (slowRead) => {
      const { service, robots, commands, onlyRow } = setup();
      const read = robots[slowRead].bind(robots) as () => Promise<never>;
      jest.spyOn(robots, slowRead).mockImplementation(() => {
        commands.stops += 1;
        return read();
      });

      await expect(service.create(REQUEST)).rejects.toThrow('emergency stop');

      expect(commands.sent).toEqual([]);
      expect(onlyRow()).toMatchObject({ state: 'FAILED', failureReason: 'emergency_stop' });
    },
  );

  it('starts only one of two missions requested at once', async () => {
    const { service, commands } = setup();

    const results = await Promise.allSettled([service.create(REQUEST), service.create(REQUEST)]);

    expect(results.map((r) => r.status).sort()).toEqual(['fulfilled', 'rejected']);
    const refused = results.find((r) => r.status === 'rejected');
    expect(refused?.reason).toBeInstanceOf(RobotBusyError);
    expect(commands.sent).toHaveLength(1);
  });

  it('keeps the final state of a mission that ends before its start is stored', async () => {
    const { service, reports, commands } = setup();
    commands.beforeAnswer = ({ missionId, robotId }) =>
      reports.missionFinished({ missionId, robotId, outcome: 'COMPLETED', reason: null });

    expect(await service.create(REQUEST)).toMatchObject({ state: 'COMPLETED', startedAt: null });
  });

  describe('when the mission was closed before the robot got its start', () => {
    /** The first command (the start) waits until `close` has closed the mission. */
    function closeBeforeStart(
      commands: FakeMissionCommands,
      close: (missionId: string) => Promise<unknown>,
    ) {
      commands.cancelAnswer = { result: 'REJECTED', reason: 'unknown_mission' };
      commands.beforeAnswer = async ({ missionId }) => {
        commands.beforeAnswer = undefined;
        await close(missionId);
        // From now on the robot has the mission.
        commands.cancelAnswer = { result: 'ACCEPTED' };
      };
    }

    it.each<RobotAnswer>([{ result: 'ACCEPTED' }, { result: 'NOT_CONFIRMED' }])(
      'cancels it on the robot too, after a cancellation that overtook the start (%j)',
      async (answer) => {
        const { service, commands } = setup();
        commands.answer = answer;
        closeBeforeStart(commands, (missionId) => service.cancel(missionId, OPERATOR));

        const mission = await service.create(REQUEST);

        expect(mission.state).toBe('CANCELLED');
        expect(commands.sent.map(([type]) => type)).toEqual(['start', 'cancel', 'cancel']);
      },
    );

    it('cancels it on the robot too, after a hello that did not know it yet', async () => {
      const { service, reports, commands } = setup();
      closeBeforeStart(commands, () =>
        reports.robotsReported(
          [{ robotId: ROBOT, activeMissionId: null, lastMission: null }],
          new Date(NOW.getTime() + 60_000),
        ),
      );

      expect(await service.create(REQUEST)).toMatchObject({ failureReason: 'lost_by_robot' });
      expect(commands.sent.map(([type]) => type)).toEqual(['start', 'cancel']);
    });

    it('logs it when the robot could not be told', async () => {
      const { service, commands, logger } = setup();
      closeBeforeStart(commands, async (missionId) => {
        await service.cancel(missionId, OPERATOR);
      });
      const cancel = commands.cancel.bind(commands);
      commands.cancel = async (mission) => {
        const answer = await cancel(mission);
        return commands.sent.length === 3 ? { result: 'NOT_CONNECTED' } : answer;
      };

      expect(await service.create(REQUEST)).toMatchObject({ state: 'CANCELLED' });
      expect(logger.error).toHaveBeenCalledTimes(1);
    });
  });

  it('answers with the stored mission when the start was accepted but could not be stored', async () => {
    const { service, repository, commands } = setup();
    commands.beforeAnswer = () => {
      repository.isDown = true;
    };

    // The robot is on its way: an error would invite the operator to try again.
    expect(await service.create(REQUEST)).toMatchObject({ state: 'ASSIGNED' });
  });

  it("still gives the robot's refusal when it could not be stored", async () => {
    const { service, repository, commands } = setup();
    commands.answer = { result: 'REJECTED', reason: 'outside_warehouse' };
    commands.beforeAnswer = () => {
      repository.isDown = true;
    };

    await expect(service.create(REQUEST)).rejects.toThrow('outside the warehouse');
  });
});

describe('MissionService.cancel', () => {
  it.each<MissionState>(['ASSIGNED', 'IN_PROGRESS'])('cancels an %s mission', async (state) => {
    const { service, existing } = setup();
    const { missionId } = await existing(state);

    expect(await service.cancel(missionId, OPERATOR)).toMatchObject({
      state: 'CANCELLED',
      failureReason: null,
      endedAt: NOW,
    });
  });

  it("succeeds when the robot's mission_finished arrives before its answer", async () => {
    const { service, reports, commands, existing } = setup();
    const { missionId } = await existing('IN_PROGRESS');
    commands.beforeAnswer = ({ robotId }) =>
      reports.missionFinished({ missionId, robotId, outcome: 'CANCELLED', reason: null });

    expect(await service.cancel(missionId, OPERATOR)).toMatchObject({ state: 'CANCELLED' });
  });

  it('answers that the mission ended when it completes first', async () => {
    const { service, reports, commands, existing, onlyRow } = setup();
    const { missionId } = await existing('IN_PROGRESS');
    commands.answer = { result: 'REJECTED', reason: 'unknown_mission' };
    commands.beforeAnswer = ({ robotId }) =>
      reports.missionFinished({ missionId, robotId, outcome: 'COMPLETED', reason: null });

    await expect(service.cancel(missionId, OPERATOR)).rejects.toThrow('already ended: COMPLETED');
    expect(onlyRow()).toMatchObject({ state: 'COMPLETED' });
  });

  it('cancels an ASSIGNED mission that the robot never had', async () => {
    const { service, commands, existing } = setup();
    const { missionId } = await existing('ASSIGNED');
    commands.answer = { result: 'REJECTED', reason: 'unknown_mission' };

    expect(await service.cancel(missionId, OPERATOR)).toMatchObject({ state: 'CANCELLED' });
  });

  it.each<[RobotAnswer, new (message: string) => Error, string]>([
    [{ result: 'REJECTED', reason: 'unknown_mission' }, MissionRefusedError, 'no longer runs'],
    [{ result: 'REJECTED', reason: 'expired' }, MissionRefusedError, 'expired'],
    [{ result: 'SUPERSEDED' }, MissionRefusedError, 'emergency stop'],
    [{ result: 'NOT_CONNECTED' }, MissionUnavailableError, 'not connected'],
    [{ result: 'NOT_STORED' }, MissionUnavailableError, 'not sent'],
    [{ result: 'NOT_CONFIRMED' }, NotConfirmedError, 'may still be on its way'],
  ])('%j: an error, and the state does not change', async (answer, errorType, message) => {
    const { service, commands, existing, onlyRow } = setup();
    const { missionId } = await existing('IN_PROGRESS');
    commands.answer = answer;

    const cancellation = service.cancel(missionId, OPERATOR);

    await expect(cancellation).rejects.toBeInstanceOf(errorType);
    await expect(cancellation).rejects.toThrow(message);
    expect(onlyRow()).toMatchObject({ state: 'IN_PROGRESS', endedAt: null });
  });

  it.each<MissionState>(['COMPLETED', 'FAILED', 'CANCELLED'])(
    'refuses a mission that is already %s, without a command',
    async (state) => {
      const { service, commands, existing } = setup();
      const { missionId } = await existing(state);

      await expect(service.cancel(missionId, OPERATOR)).rejects.toThrow(`already ended: ${state}`);
      expect(commands.sent).toEqual([]);
    },
  );

  it('refuses an unknown mission', async () => {
    await expect(setup().service.cancel('unknown', OPERATOR)).rejects.toBeInstanceOf(NotFoundError);
  });
});
