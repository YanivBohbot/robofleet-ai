import { CommandNotSentError } from '../modules/control/domain/errors';
import { RobotNotFoundError } from '../modules/fleet/domain/errors';
import type { Robot } from '../modules/fleet/domain/robot';
import { unknownLiveState } from '../modules/live-state/domain/live-state';
import { MissionUnavailableError } from '../modules/mission/domain/errors';
import type { Mission } from '../modules/mission/domain/mission';
import { ControlMissionCommands, FleetMissionRobots } from './robot-missions';

const ROBOT: Robot = {
  robotId: 'rbt-1',
  serialNumber: '1',
  model: 'sim-amr-v1',
  siteId: 'warehouse-1',
  capabilities: ['navigate'],
  firmwareVersion: null,
  softwareVersion: null,
  lifecycleState: 'ACTIVE',
  registeredAt: new Date('2026-12-07T10:00:00.000Z'),
};
const MISSION: Mission = {
  missionId: '0193b0a0-0000-7000-8000-0000000000aa',
  robotId: 'rbt-1',
  target: { xM: 30, yM: 20 },
  state: 'ASSIGNED',
  failureReason: null,
  requestedBy: 'creator',
  createdAt: new Date('2026-12-28T10:00:00.000Z'),
  startedAt: null,
  endedAt: null,
};

function robots(options: { registry?: () => Promise<Robot>; live?: () => Promise<never> }) {
  return new FleetMissionRobots(
    { get: options.registry ?? (() => Promise.resolve(ROBOT)) },
    { get: options.live ?? (() => Promise.resolve(unknownLiveState('rbt-1'))) },
    { error: jest.fn() },
    20,
  );
}

describe('FleetMissionRobots (fleet and live state -> mission port)', () => {
  it('says whether a registered robot is in service and can navigate', async () => {
    expect(await robots({}).findRegistered('rbt-1')).toEqual({ isActive: true, canNavigate: true });
    const other: Robot = { ...ROBOT, lifecycleState: 'MAINTENANCE', capabilities: ['monitor'] };
    expect(
      await robots({ registry: () => Promise.resolve(other) }).findRegistered('rbt-1'),
    ).toEqual({ isActive: false, canNavigate: false });
  });

  it('answers null for an unknown robot', async () => {
    const registry = () => Promise.reject(new RobotNotFoundError('rbt-1'));

    expect(await robots({ registry }).findRegistered('rbt-1')).toBeNull();
  });

  it.each<[string, () => Promise<never>]>([
    ['is down', () => Promise.reject(new Error('refused'))],
    ['hangs', () => new Promise(() => undefined)],
  ])('is unavailable when a store %s', async (_case, fail) => {
    await expect(robots({ registry: fail }).findRegistered('rbt-1')).rejects.toBeInstanceOf(
      MissionUnavailableError,
    );
    await expect(robots({ live: fail }).readLive('rbt-1')).rejects.toBeInstanceOf(
      MissionUnavailableError,
    );
  });
});

describe('ControlMissionCommands (control -> mission port)', () => {
  it('sends the start for its creator, and the cancellation for who asked it', async () => {
    const send = jest.fn(() => Promise.resolve({ commandId: 'c', result: 'ACCEPTED' as const }));
    const commands = new ControlMissionCommands({ send, stopCount: () => 4 });

    expect(await commands.start(MISSION, 3)).toMatchObject({ result: 'ACCEPTED' });
    await commands.cancel(MISSION, 'canceller');

    const { missionId, target } = MISSION;
    expect(send.mock.calls).toEqual([
      ['rbt-1', { type: 'START_MISSION', missionId, target }, 'creator', 3],
      ['rbt-1', { type: 'CANCEL_MISSION', missionId }, 'canceller', undefined],
    ]);
  });

  it('answers NOT_STORED when the command could not be stored, so was not sent', async () => {
    const commands = new ControlMissionCommands({
      send: () => Promise.reject(new CommandNotSentError()),
      stopCount: () => 0,
    });

    expect(await commands.start(MISSION, 0)).toEqual({ result: 'NOT_STORED' });
  });
});
