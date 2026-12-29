import {
  FakeRegisteredRobots,
  FakeRobotConnection,
  InMemoryCommandRepository,
  settle,
  type SentCommand,
} from '../../../../test/fakes/robot-control';
import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import {
  CommandNotSentError,
  ManualControlRefusedError,
  RobotNotConfirmedError,
  RobotUnavailableError,
  TooManyRequestsError,
  UnknownRobotError,
} from '../domain/errors';
import type { DrivingReport } from '../domain/robot-message';
import { ManualDrivingService } from './manual-driving.service';
import { RobotCommandService } from './robot-command.service';
import { RobotConnections } from './robot-connections';

const ROBOT = 'rbt-sim-amr-0001';
const OPERATOR: AuthenticatedUser = { id: 'operator', role: 'FLEET_OPERATOR' };
const OTHER_OPERATOR: AuthenticatedUser = { id: 'other-operator', role: 'FLEET_OPERATOR' };
const ADMIN: AuthenticatedUser = { id: 'admin', role: 'ADMIN' };
const OTHER_ADMIN: AuthenticatedUser = { id: 'other-admin', role: 'ADMIN' };
const START_MS = Date.parse('2026-12-28T10:00:00.000Z');

const forward = (sequence: number) => ({ sequence, linearMps: 0.8, angularRadps: -0.5 });

function setup() {
  const clock = { nowMs: START_MS };
  const now = () => new Date(clock.nowMs);
  const connections = new RobotConnections();
  const repository = new InMemoryCommandRepository();
  const robots = new FakeRegisteredRobots();
  robots.robotIds.add(ROBOT);
  const logger = { log: jest.fn(), warn: jest.fn(), error: jest.fn() };
  const timeouts = { commandMs: 50, helloMs: 30, retryMs: 30 };
  const commands = new RobotCommandService(connections, repository, robots, logger, timeouts, now);
  const driving = new ManualDrivingService(connections, commands, logger, now);
  const robot = new FakeRobotConnection();
  connections.attach(ROBOT, robot, connections.nextHelloNumber());

  const answer = (command: SentCommand, reason: string | null) => {
    commands.receiveAnswer({
      commandId: command.command_id,
      robotId: ROBOT,
      result: reason === null ? 'ACCEPTED' : 'REJECTED',
      reason: reason as never,
    });
  };
  /** From now on the robot answers at once: null accepts, a reason rejects. */
  const robotAnswers = (reason: string | null) => {
    robot.onCommand = (command) => {
      answer(command, reason);
    };
  };
  robotAnswers(null);

  /** The robot tells its state for one session. */
  const report = (sessionId: string, change: Partial<DrivingReport> = {}) => {
    const state: DrivingReport = {
      robotId: ROBOT,
      sessionId,
      state: 'DRIVING',
      endReason: null,
      lastSequence: 0,
      pose: { xM: 12.4, yM: 3.25, yawRad: 1.5 },
      velocity: { linearMps: 0.8, angularRadps: -0.5 },
      ...change,
    };
    driving.receiveState(state);
    return state;
  };
  const ended = (sessionId: string, endReason: DrivingReport['endReason']) =>
    report(sessionId, { state: 'ENDED', endReason });

  /** Holds the database write that follows the robot's answer. Call the result to let it go. */
  const holdSavedAnswer = (): (() => void) => {
    let letGo: () => void = () => undefined;
    jest
      .spyOn(repository, 'saveAnswer')
      .mockImplementationOnce(() => new Promise((resolve) => (letGo = resolve)));
    return () => {
      letGo();
    };
  };
  const drive = (sessionId: string, sequence: number, user = OPERATOR) =>
    driving.drive(ROBOT, sessionId, user.id, forward(sequence));
  const stop = () => commands.send(ROBOT, { type: 'EMERGENCY_STOP' }, ADMIN.id);
  const sentTypes = () => robot.commands.map((command) => command.type);
  const startedSession = () =>
    robot.commands.filter((c) => c.type === 'START_MANUAL').at(-1)?.session_id ?? '';

  return {
    clock,
    connections,
    repository,
    robots,
    logger,
    commands,
    driving,
    robot,
    answer,
    robotAnswers,
    report,
    ended,
    holdSavedAnswer,
    drive,
    stop,
    sentTypes,
    startedSession,
  };
}

describe('ManualDrivingService.take', () => {
  it('starts a session of its own on the robot, and stores who asked', async () => {
    const { driving, robot, repository } = setup();

    const sessionId = await driving.take(ROBOT, OPERATOR);

    expect(sessionId).toMatch(/^[0-9a-f-]{36}$/);
    expect(robot.commands).toMatchObject([{ type: 'START_MANUAL', session_id: sessionId }]);
    expect([...repository.rows.values()]).toMatchObject([
      { type: 'START_MANUAL', sessionId, requestedBy: OPERATOR.id, result: 'ACCEPTED' },
    ]);
  });

  it('lets only one of two simultaneous takes through, even for an ADMIN', async () => {
    const { driving, drive, sentTypes } = setup();

    const [first, second] = await Promise.allSettled([
      driving.take(ROBOT, OPERATOR),
      driving.take(ROBOT, ADMIN),
    ]);

    expect(second).toMatchObject({ reason: expect.any(ManualControlRefusedError) as Error });
    expect(sentTypes()).toEqual(['START_MANUAL']);
    expect(first.status === 'fulfilled' && drive(first.value, 1)).toBeNull();
  });

  it.each([
    ['an operator', 'another operator', OPERATOR, OTHER_OPERATOR],
    ['an ADMIN', 'an operator', ADMIN, OPERATOR],
    ['an ADMIN', 'another ADMIN', ADMIN, OTHER_ADMIN],
  ])('does not give the robot of %s to %s', async (_driver, _other, driver, other) => {
    const { driving, drive, sentTypes } = setup();
    const sessionId = await driving.take(ROBOT, driver);

    await expect(driving.take(ROBOT, other)).rejects.toThrow(/already driven by another user/);

    expect(sentTypes()).toEqual(['START_MANUAL']);
    expect(() => drive(sessionId, 1, driver)).not.toThrow();
  });

  it.each([
    ['an ADMIN take over from an operator', OPERATOR, ADMIN],
    ['a driver replace their own session', OPERATOR, OPERATOR],
  ])('lets %s, and tells the old session why it ended', async (_case, driver, next) => {
    const { driving, drive, ended } = setup();
    const oldSession = await driving.take(ROBOT, driver);

    const newSession = await driving.take(ROBOT, next);
    ended(oldSession, 'replaced');

    expect(() => drive(oldSession, 1, driver)).toThrow(/another driving session replaced this one/);
    expect(drive(newSession, 1, next)).toBeNull();
  });

  it('keeps the old session when the robot refuses the takeover', async () => {
    const { driving, drive, robotAnswers, robot } = setup();
    const oldSession = await driving.take(ROBOT, OPERATOR);
    robotAnswers('expired');

    await expect(driving.take(ROBOT, ADMIN)).rejects.toThrow(ManualControlRefusedError);

    drive(oldSession, 1);
    expect(robot.drives).toMatchObject([{ session_id: oldSession, sequence: 1 }]);
  });

  it('lets the old driver drive until the robot has accepted the new one', async () => {
    const { driving, drive, robot, answer, startedSession } = setup();
    const oldSession = await driving.take(ROBOT, OPERATOR);
    robot.onCommand = undefined;
    const takeover = driving.take(ROBOT, ADMIN);
    await settle();

    drive(oldSession, 1);
    expect(robot.drives).toHaveLength(1);

    answer(robot.commands[1] as SentCommand, null);
    expect(await takeover).toBe(startedSession());
    expect(() => drive(oldSession, 2)).toThrow(ManualControlRefusedError);
  });

  it.each([
    ['charging_or_returning', 'charging or going back to its charger'],
    ['another_mission_active', 'on a mission'],
    ['emergency_stop_active', 'emergency stopped'],
    ['unknown_session', 'did not understand'],
  ])('explains the refusal %s, and frees the robot', async (reason, text) => {
    const { driving, robotAnswers } = setup();
    robotAnswers(reason);
    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(text);

    robotAnswers(null);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it('frees the robot when nothing could be sent', async () => {
    const { driving, repository, connections, robot } = setup();
    await expect(driving.take('rbt-ghost', OPERATOR)).rejects.toThrow(UnknownRobotError);

    repository.database = 'down';
    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(CommandNotSentError);
    repository.database = 'up';

    connections.release(robot);
    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(RobotUnavailableError);
    connections.attach(ROBOT, robot, connections.nextHelloNumber());

    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it('sends nothing more after a start that the robot did not confirm', async () => {
    const { driving, robot, robotAnswers, sentTypes } = setup();
    robot.onCommand = undefined;

    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(RobotNotConfirmedError);
    robotAnswers(null);
    await settle();

    // An automatic END_MANUAL would send a waiting robot on patrol, with nobody in control.
    expect(sentTypes()).toEqual(['START_MANUAL']);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  describe('a takeover that the robot did not confirm', () => {
    async function unconfirmedTakeover() {
      const context = setup();
      const oldSession = await context.driving.take(ROBOT, OPERATOR);
      context.robot.onCommand = undefined;
      const takeover = context.driving.take(ROBOT, ADMIN);
      return { ...context, oldSession, takeover };
    }

    it.each(['before', 'after'])(
      'ends the old session when the robot says so %s the time limit',
      async (moment) => {
        const { drive, ended, robot, takeover, oldSession } = await unconfirmedTakeover();
        if (moment === 'before') {
          ended(oldSession, 'replaced');
        }
        await expect(takeover).rejects.toThrow(/you do not have control/);
        if (moment === 'after') {
          ended(oldSession, 'replaced');
        }

        expect(() => drive(oldSession, 1)).toThrow(/another driving session replaced this one/);
        expect(robot.drives).toEqual([]);
      },
    );

    it('keeps the old session when the robot never got the start', async () => {
      const { drive, report, robot, takeover, oldSession, clock } = await unconfirmedTakeover();
      await expect(takeover).rejects.toThrow(RobotNotConfirmedError);

      for (let sequence = 1; sequence <= 60; sequence += 1) {
        clock.nowMs += 100;
        report(oldSession);
        drive(oldSession, sequence);
      }

      expect(robot.drives).toHaveLength(60);
    });
  });
});

describe('ManualDrivingService: what happens while a start is being stored', () => {
  it('does not activate a session that the robot has already ended', async () => {
    const { driving, drive, ended, holdSavedAnswer, startedSession } = setup();
    const letGo = holdSavedAnswer();
    const take = driving.take(ROBOT, OPERATOR);
    await settle();
    const sessionId = startedSession();

    ended(sessionId, 'no_orders');
    letGo();

    await expect(take).rejects.toThrow(/no order arrived for 5 seconds/);
    expect(() => drive(sessionId, 1)).toThrow(ManualControlRefusedError);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it('is not disturbed by the end of the session it replaces', async () => {
    const { driving, drive, ended, holdSavedAnswer } = setup();
    const oldSession = await driving.take(ROBOT, OPERATOR);
    const letGo = holdSavedAnswer();
    const takeover = driving.take(ROBOT, ADMIN);
    await settle();

    ended(oldSession, 'replaced');
    letGo();

    expect(drive(await takeover, 1, ADMIN)).toBeNull();
  });

  it('gives the state that arrived meanwhile to the first order', async () => {
    const { driving, drive, report, holdSavedAnswer, startedSession } = setup();
    const letGo = holdSavedAnswer();
    const take = driving.take(ROBOT, OPERATOR);
    await settle();
    const state = report(startedSession());
    letGo();

    expect(drive(await take, 1)).toEqual(state);
  });

  it('is refused when an emergency stop was requested after the robot accepted', async () => {
    const { driving, drive, stop, holdSavedAnswer, startedSession } = setup();
    const letGo = holdSavedAnswer();
    const take = driving.take(ROBOT, OPERATOR);
    await settle();

    await stop();
    letGo();

    await expect(take).rejects.toThrow(/an emergency stop was requested/);
    expect(() => drive(startedSession(), 1)).toThrow(ManualControlRefusedError);
  });

  it('is not sent when an emergency stop was requested before', async () => {
    const { driving, stop, sentTypes } = setup();

    const take = driving.take(ROBOT, OPERATOR);
    const stopped = stop();

    await expect(take).rejects.toThrow(/emergency stop was requested meanwhile/);
    await stopped;
    expect(sentTypes()).toEqual(['EMERGENCY_STOP']);
  });
});

describe('ManualDrivingService.drive', () => {
  it('forwards the order as it is, valid for 500 ms, and stores nothing', async () => {
    const { driving, drive, robot, repository, report } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    expect(drive(sessionId, 7)).toBeNull();
    const state = report(sessionId, { lastSequence: 7 });
    expect(drive(sessionId, 9)).toEqual(state);

    expect(robot.drives).toEqual(
      [7, 9].map((sequence) => ({
        robot_id: ROBOT,
        session_id: sessionId,
        sequence,
        expires_at: '2026-12-28T10:00:00.500Z',
        linear_mps: 0.8,
        angular_radps: -0.5,
      })),
    );
    expect(repository.rows.size).toBe(1);
  });

  it('does not forward a repeated or older order, and still gives the state', async () => {
    const { driving, drive, robot, report } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    drive(sessionId, 5);
    const state = report(sessionId, { lastSequence: 5 });

    expect(drive(sessionId, 5)).toEqual(state);
    expect(drive(sessionId, 4)).toEqual(state);

    expect(robot.drives.map((order) => order.sequence)).toEqual([5]);
  });

  it("refuses someone else's session, an unknown one and one of another robot", async () => {
    const { driving, drive, robot } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    expect(() => drive(sessionId, 1, ADMIN)).toThrow(/belongs to another user/);
    expect(() => drive('0193b0a0-0000-7000-8000-0000000000ff', 1)).toThrow(/Take control again/);
    expect(() => driving.drive('rbt-ghost', sessionId, OPERATOR.id, forward(1))).toThrow(
      ManualControlRefusedError,
    );
    expect(robot.drives).toEqual([]);
  });

  it('refuses more than 30 orders in one second, then goes on', async () => {
    const { driving, drive, robot, clock } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    for (let sequence = 1; sequence <= 30; sequence += 1) {
      drive(sessionId, sequence);
      clock.nowMs += 10;
    }

    expect(() => drive(sessionId, 31)).toThrow(TooManyRequestsError);
    expect(robot.drives).toHaveLength(30);

    clock.nowMs = START_MS + 1_000; // The first order is one second old.
    drive(sessionId, 31);
    expect(() => drive(sessionId, 32)).toThrow(TooManyRequestsError);
  });

  it('says that nothing was sent when the robot is not connected', async () => {
    const { driving, drive, robot, connections } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    connections.release(robot);

    expect(() => drive(sessionId, 1)).toThrow(RobotUnavailableError);

    // Back in time: the same session goes on, and the lost order used no number.
    connections.attach(ROBOT, robot, connections.nextHelloNumber());
    drive(sessionId, 1);
    expect(robot.drives).toHaveLength(1);
  });

  it.each([
    ['released', 'you released control'],
    ['emergency_stop', 'an emergency stop was requested'],
    ['no_orders', 'no order arrived for 5 seconds'],
    ['replaced', 'another driving session replaced this one'],
    [null, 'the robot no longer reports this session'],
  ] as const)('says why the robot ended the session (%s)', async (reason, text) => {
    const { driving, drive, ended, robot } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    ended(sessionId, reason);

    expect(() => drive(sessionId, 1)).toThrow(text);
    expect(robot.drives).toEqual([]);
  });

  it('ends the session at an emergency stop, without waiting for the robot', async () => {
    const { driving, drive, robot, stop } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    robot.onCommand = undefined;

    const stopped = stop();

    expect(() => drive(sessionId, 1)).toThrow(/an emergency stop was requested/);
    expect(robot.drives).toEqual([]);
    await stopped;
  });
});

describe('ManualDrivingService: a session needs orders and reports', () => {
  /** Runs `each` every 100 ms of the test's clock. */
  function play(clock: { nowMs: number }, durationMs: number, each: () => void): void {
    for (let passedMs = 0; passedMs < durationMs; passedMs += 100) {
      clock.nowMs += 100;
      each();
    }
  }

  it('lives while both arrive', async () => {
    const { driving, drive, report, clock } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    let sequence = 0;

    play(clock, 12_000, () => {
      drive(sessionId, (sequence += 1));
      report(sessionId);
    });

    await expect(driving.take(ROBOT, OTHER_OPERATOR)).rejects.toThrow(ManualControlRefusedError);
  });

  it('ends 5 s after a simulator restart, although the browser keeps sending', async () => {
    const { driving, drive, report, clock, robot } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    report(sessionId);
    let sequence = 0;

    play(clock, 5_000, () => drive(sessionId, (sequence += 1)));
    clock.nowMs += 1;

    expect(() => drive(sessionId, sequence + 1)).toThrow(/no longer reports this session/);
    expect(robot.drives).toHaveLength(50);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it.each<[string, (send: (sequence: number) => unknown) => void]>([
    ['no order at all', () => undefined],
    ['only repeated orders', (send) => send(1)],
  ])('ends after 5 s with %s, although the robot reports', async (_case, order) => {
    const { driving, drive, report, clock } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    drive(sessionId, 1);

    play(clock, 5_000, () => {
      order((sequence) => drive(sessionId, sequence));
      report(sessionId);
    });
    clock.nowMs += 1;

    expect(() => drive(sessionId, 2)).toThrow(/no order arrived for 5 seconds/);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it('is not revived by a late report', async () => {
    const { driving, drive, report, clock } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    clock.nowMs += 4_000;
    drive(sessionId, 1);
    clock.nowMs += 1_001;

    report(sessionId);

    expect(() => drive(sessionId, 2)).toThrow(/no longer reports this session/);
  });

  it('ignores a report about a session it does not know', async () => {
    const { driving, report, drive } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    report('0193b0a0-0000-7000-8000-0000000000ff');

    expect(drive(sessionId, 1)).toBeNull();
  });
});

describe('ManualDrivingService.release', () => {
  it('ends the session on the robot and frees it', async () => {
    const { driving, sentTypes, robot } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    await driving.release(ROBOT, sessionId, OPERATOR.id);

    expect(sentTypes()).toEqual(['START_MANUAL', 'END_MANUAL']);
    expect(robot.commands[1]?.session_id).toBe(sessionId);
    await expect(driving.take(ROBOT, OTHER_OPERATOR)).resolves.toBeDefined();
  });

  it("refuses to release someone else's session", async () => {
    const { driving, drive, sentTypes } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    await expect(driving.release(ROBOT, sessionId, ADMIN.id)).rejects.toThrow(
      ManualControlRefusedError,
    );

    expect(sentTypes()).toEqual(['START_MANUAL']);
    expect(drive(sessionId, 1)).toBeNull();
  });

  it('succeeds when the robot no longer has the session, and can be repeated', async () => {
    const { driving, robotAnswers, ended } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);
    ended(sessionId, 'no_orders');
    robotAnswers('unknown_session');

    await expect(driving.release(ROBOT, sessionId, OPERATOR.id)).resolves.toBeUndefined();
    await expect(driving.release(ROBOT, sessionId, OPERATOR.id)).resolves.toBeUndefined();
  });

  it('stops forwarding before it waits for the robot', async () => {
    const { driving, drive, robot } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    const release = driving.release(ROBOT, sessionId, OPERATOR.id);

    expect(() => drive(sessionId, 1)).toThrow(/you released control/);
    expect(robot.drives).toEqual([]);
    await release;
  });

  it.each<[string, RegExp, (s: ReturnType<typeof setup>) => void]>([
    [
      'the database is down',
      /stops by itself after 0.3 s without orders, and waits/,
      (s) => (s.repository.database = 'down'),
    ],
    [
      'the robot is not connected',
      /stops by itself after 0.3 s without orders, and waits/,
      (s) => {
        s.connections.release(s.robot);
      },
    ],
    // It may have executed the command, and then it patrols.
    [
      'the robot does not confirm',
      /^(?!.*waits).*may be moving on its own again/,
      (s) => (s.robot.onCommand = undefined),
    ],
  ])('when %s, says what the robot may do, and can be retried', async (_case, text, cut) => {
    const context = setup();
    const { driving, drive, robot, repository, connections, robotAnswers, sentTypes } = context;
    const sessionId = await driving.take(ROBOT, OPERATOR);
    cut(context);

    await expect(driving.release(ROBOT, sessionId, OPERATOR.id)).rejects.toThrow(text);
    expect(() => drive(sessionId, 1)).toThrow(ManualControlRefusedError);

    repository.database = 'up';
    connections.attach(ROBOT, robot, connections.nextHelloNumber());
    robotAnswers(null);
    await driving.release(ROBOT, sessionId, OPERATOR.id);
    expect(sentTypes().at(-1)).toBe('END_MANUAL');
  });

  it('is replaced by an emergency stop requested meanwhile', async () => {
    const { driving, stop, sentTypes } = setup();
    const sessionId = await driving.take(ROBOT, OPERATOR);

    const release = driving.release(ROBOT, sessionId, OPERATOR.id);
    const stopped = stop();

    await expect(release).rejects.toThrow(/emergency stop was requested meanwhile/);
    await stopped;
    expect(sentTypes()).toEqual(['START_MANUAL', 'EMERGENCY_STOP']);
  });
});

describe('ManualDrivingService: 10 takes and releases in 10 seconds for one user', () => {
  it('refuses the next take, sends and stores nothing for it, and lets an ADMIN take over', async () => {
    const { driving, sentTypes, repository, clock } = setup();
    for (let i = 0; i < 10; i += 1) {
      await driving.take(ROBOT, OPERATOR);
      clock.nowMs += 100;
    }

    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(TooManyRequestsError);

    expect(sentTypes()).toHaveLength(10);
    expect(repository.rows.size).toBe(10);
    await expect(driving.take(ROBOT, ADMIN)).resolves.toBeDefined();

    clock.nowMs = START_MS + 10_000; // The first request is 10 seconds old.
    await expect(driving.take(ROBOT, OPERATOR)).resolves.toBeDefined();
    await expect(driving.take(ROBOT, OPERATOR)).rejects.toThrow(TooManyRequestsError);
  });

  it('counts the releases too, and forwards no order after a refused one', async () => {
    const { driving, drive, sentTypes } = setup();
    let sessionId = '';
    for (let i = 0; i < 5; i += 1) {
      sessionId = await driving.take(ROBOT, OPERATOR);
      if (i < 4) {
        await driving.release(ROBOT, sessionId, OPERATOR.id);
      }
    }
    await driving.take('rbt-ghost', OPERATOR).catch(() => undefined); // The tenth.

    await expect(driving.release(ROBOT, sessionId, OPERATOR.id)).rejects.toThrow(
      TooManyRequestsError,
    );

    expect(sentTypes()).toHaveLength(9);
    expect(() => drive(sessionId, 1)).toThrow(/you released control/);
  });

  it('forgets the users who stopped', async () => {
    const { driving, clock } = setup();
    await driving.take(ROBOT, OPERATOR);
    clock.nowMs += 10_000;

    await driving.take(ROBOT, ADMIN);

    expect([...driving['recentRequestsMs'].keys()]).toEqual([ADMIN.id]);
  });

  it('never limits the emergency stop, nor the orders', async () => {
    const { driving, drive, stop } = setup();
    let sessionId = '';
    for (let i = 0; i < 10; i += 1) {
      sessionId = await driving.take(ROBOT, ADMIN);
    }

    expect(drive(sessionId, 1, ADMIN)).toBeNull();
    // The same user.
    await expect(stop()).resolves.toMatchObject({ result: 'ACCEPTED' });
  });
});
