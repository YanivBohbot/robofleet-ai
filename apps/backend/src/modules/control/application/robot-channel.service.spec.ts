import {
  FakeRegisteredRobots,
  FakeRobotConnection,
  settle,
} from '../../../../test/fakes/robot-control';
import type {
  CommandAnswer,
  DrivingReport,
  MissionFinished,
  RobotReport,
} from '../domain/robot-message';
import { MAX_WAITING_MESSAGES, RobotChannelService } from './robot-channel.service';
import { RobotConnections } from './robot-connections';

const [R1, R2] = ['rbt-sim-amr-0001', 'rbt-sim-amr-0002'] as const;
const MISSION = '0193b0a0-0000-7000-8000-0000000000aa';
const COMMAND = '0193b0a0-0000-7000-8000-000000000001';
const SESSION = '0193b0a0-0000-7000-8000-0000000000bb';
const RETRY_MS = 20;
const NOW = new Date('2026-12-28T10:00:00.000Z');

const message = (event: string, data: object) => JSON.stringify({ event, data });
const hello = (...robotIds: string[]) =>
  message('hello', {
    robots: robotIds.map((robot_id) => ({
      robot_id,
      emergency_stopped: false,
      active_mission_id: null,
      last_mission: null,
    })),
  });
const commandResult = (robot_id: string) =>
  message('command_result', { command_id: COMMAND, robot_id, result: 'ACCEPTED', reason: null });
const missionFinished = (robot_id: string) =>
  message('mission_finished', {
    mission_id: MISSION,
    robot_id,
    outcome: 'COMPLETED',
    reason: null,
  });

const drivingState = (robot_id: string) =>
  message('driving_state', {
    robot_id,
    session_id: SESSION,
    state: 'DRIVING',
    end_reason: null,
    last_sequence: 1,
    pose: { frame_id: 'map', x_m: 1, y_m: 2, yaw_rad: 0 },
    velocity: { linear_x_mps: 0.5, angular_z_radps: 0 },
  });

const wait = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function setup() {
  const connections = new RobotConnections();
  const robots = new FakeRegisteredRobots();
  robots.robotIds.add(R1).add(R2);
  const receiveAnswer = jest.fn<undefined, [CommandAnswer]>();
  const receiveState = jest.fn<undefined, [DrivingReport]>();
  const logger = { log: jest.fn(), warn: jest.fn(), error: jest.fn() };
  const channel = new RobotChannelService(
    connections,
    robots,
    { receiveAnswer },
    { receiveState },
    logger,
    { commandMs: 30, helloMs: 30, retryMs: RETRY_MS },
    () => NOW,
  );
  const robotsReported = jest.fn<Promise<void>, [readonly RobotReport[], Date]>(() =>
    Promise.resolve(),
  );
  const missionFinishedCall = jest.fn<Promise<void>, [MissionFinished]>(() => Promise.resolve());
  const listener = { robotsReported, missionFinished: missionFinishedCall };
  channel.setListener(listener);
  /** The robot ids of each call to the listener. */
  const reported = () =>
    robotsReported.mock.calls.map(([reports]) => reports.map((report) => report.robotId));
  const connect = () => {
    const connection = new FakeRobotConnection();
    channel.connected(connection);
    return connection;
  };
  return {
    channel,
    connections,
    robots,
    receiveAnswer,
    receiveState,
    logger,
    listener,
    robotsReported,
    missionFinishedCall,
    reported,
    connect,
  };
}

describe('RobotChannelService: hello', () => {
  it('makes the registered robots reachable and tells the listener', async () => {
    const { channel, connections, connect, reported, listener } = setup();
    const connection = connect();

    channel.received(connection, hello(R1, R2));
    await settle();

    expect(connections.holderOf(R1)).toBe(connection);
    expect(connections.holderOf(R2)).toBe(connection);
    expect(reported()).toEqual([[R1, R2]]);
    expect(listener.robotsReported.mock.calls[0]?.[1]).toEqual(NOW);
  });

  it('ignores an unknown robot with a warning, and keeps the others', async () => {
    const { channel, connections, connect, reported, logger } = setup();
    const connection = connect();

    channel.received(connection, hello('rbt-ghost', R1));
    await settle();

    expect(connections.holderOf('rbt-ghost')).toBeUndefined();
    expect(reported()).toEqual([[R1]]);
    expect(logger.warn).toHaveBeenCalledTimes(1);
    expect(connection.closedWith).toBeUndefined();
  });

  it('accepts a repeated hello: it adds or refreshes robots and removes none', async () => {
    const { channel, connections, connect, reported } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));
    channel.received(connection, hello(R2));
    channel.received(connection, hello(R2));
    await settle();

    expect(connections.holderOf(R1)).toBe(connection);
    expect(connections.holderOf(R2)).toBe(connection);
    expect(reported()).toEqual([[R1], [R2], [R2]]);
  });

  it('does not ask the registry again for a robot the connection already holds', async () => {
    const { channel, connections, robots, connect } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();
    robots.database = 'down';

    channel.received(connection, hello(R1));
    await settle();

    expect(connection.closedWith).toBeUndefined();
    expect(connections.holderOf(R1)).toBe(connection);
  });

  it('closes a connection that does not say hello in time', async () => {
    const { connect } = setup();
    const connection = connect();

    await new Promise((resolve) => setTimeout(resolve, 60));

    expect(connection.closedWith).toBe('NO_HELLO');
  });

  it('keeps a connection that said hello', async () => {
    const { channel, connect } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));

    await new Promise((resolve) => setTimeout(resolve, 60));

    expect(connection.closedWith).toBeUndefined();
  });

  it('does not attach robots to a connection that closed during the registry lookup', async () => {
    const { channel, connections, connect, listener } = setup();
    const connection = connect();

    channel.received(connection, hello(R1));
    channel.disconnected(connection);
    await settle();

    expect(connections.holderOf(R1)).toBeUndefined();
    expect(listener.robotsReported).not.toHaveBeenCalled();
  });

  it.each(['down', 'hanging'] as const)(
    'looks the robots up again after a registry failure (%s), on the same connection',
    async (database) => {
      const { channel, connections, robots, connect, reported } = setup();
      robots.database = database;
      const connection = connect();
      channel.received(connection, hello(R1));
      await wait(35); // Past the first failure: at once, or after the 30 ms lookup timeout.
      expect(connections.holderOf(R1)).toBeUndefined();

      robots.database = 'up';
      await wait(60);

      expect(connection.closedWith).toBeUndefined();
      expect(connections.holderOf(R1)).toBe(connection);
      expect(reported()).toEqual([[R1]]);
    },
  );

  it('makes the robots of a second hello reachable while the listener still fails on the first', async () => {
    const { channel, connections, connect, robotsReported } = setup();
    robotsReported.mockRejectedValue(new Error('database is down'));
    const connection = connect();

    channel.received(connection, hello(R1));
    channel.received(connection, hello(R2));
    await settle();

    expect(connections.holderOf(R1)).toBe(connection);
    expect(connections.holderOf(R2)).toBe(connection);
    channel.disconnected(connection);
  });
});

describe('RobotChannelService: ownership', () => {
  it('warns when a hello takes robots from another open connection, only then', async () => {
    const { channel, connect, logger } = setup();
    const [old, current] = [connect(), connect()];
    channel.received(old, hello(R1, R2));
    channel.received(old, hello(R1, R2));
    await settle();
    expect(logger.warn).not.toHaveBeenCalled();

    channel.received(current, hello(R1));
    await settle();
    expect(logger.warn.mock.calls).toEqual([
      [{ robot_ids: [R1], count: 1 }, 'Robots taken over from another open connection'],
    ]);

    channel.disconnected(old);
    channel.received(current, hello(R2));
    await settle();
    expect(logger.warn).toHaveBeenCalledTimes(1);
  });

  it('ignores what an old connection says about a robot that moved', async () => {
    const { channel, connections, connect, listener, receiveAnswer } = setup();
    const [old, current] = [connect(), connect()];
    channel.received(old, hello(R1, R2));
    channel.received(current, hello(R1));
    await settle();

    channel.received(old, commandResult(R1));
    channel.received(old, missionFinished(R1));
    channel.received(old, missionFinished(R2));
    await settle();

    expect(receiveAnswer).not.toHaveBeenCalled();
    expect(listener.missionFinished).toHaveBeenCalledTimes(1);
    expect(listener.missionFinished).toHaveBeenCalledWith(expect.objectContaining({ robotId: R2 }));
    channel.disconnected(old);
    expect(connections.holderOf(R1)).toBe(current);
    expect(connections.holderOf(R2)).toBeUndefined();
  });
});

describe('RobotChannelService: messages', () => {
  it('passes on an answer and a finished mission', async () => {
    const { channel, connect, listener, receiveAnswer } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    channel.received(connection, commandResult(R1));
    channel.received(connection, missionFinished(R1));
    await settle();

    expect(receiveAnswer).toHaveBeenCalledWith({
      commandId: COMMAND,
      robotId: R1,
      result: 'ACCEPTED',
      reason: null,
    });
    expect(listener.missionFinished).toHaveBeenCalledWith({
      missionId: MISSION,
      robotId: R1,
      outcome: 'COMPLETED',
      reason: null,
    });
  });

  it('handles hello then mission_finished in order, but never makes an answer wait', async () => {
    const { channel, connect, listener, receiveAnswer } = setup();
    let finishReport: () => void = () => undefined;
    listener.robotsReported.mockReturnValue(
      new Promise((resolve) => {
        finishReport = resolve;
      }),
    );
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    channel.received(connection, missionFinished(R1));
    channel.received(connection, commandResult(R1));
    await settle();
    expect(receiveAnswer).toHaveBeenCalledTimes(1);
    expect(listener.missionFinished).not.toHaveBeenCalled();

    finishReport();
    await settle();
    expect(listener.missionFinished).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['an invalid message', '{"event":"hello","data":{"robots":"secret-value"}}'],
    ['a message before hello', missionFinished(R1)],
  ])('closes on %s, logs no content and ignores what follows', async (_case, text) => {
    const { channel, connections, connect, logger } = setup();
    const connection = connect();

    channel.received(connection, text);
    channel.received(connection, hello(R1));
    await settle();

    expect(connection.closedWith).toBe('INVALID_MESSAGE');
    expect(connections.holderOf(R1)).toBeUndefined();
    expect(logger.warn).toHaveBeenCalledTimes(1);
    expect(JSON.stringify(logger.warn.mock.calls)).not.toContain('secret-value');
  });

  it('makes the robots unreachable as soon as it closes the connection', async () => {
    const { channel, connections, connect } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    channel.received(connection, 'not json');

    expect(connections.holderOf(R1)).toBeUndefined();
  });

  describe('when the listener fails', () => {
    const failure = new Error('connect to db-7.internal refused');

    it('repeats the same message until it succeeds, then the next ones in order', async () => {
      const { channel, connect, robotsReported, missionFinishedCall, connections, logger } =
        setup();
      const calls: string[] = [];
      let databaseIsDown = true;
      robotsReported.mockImplementation(() => {
        calls.push('hello');
        return databaseIsDown ? Promise.reject(failure) : Promise.resolve();
      });
      missionFinishedCall.mockImplementation(({ robotId }) => {
        calls.push(robotId);
        return Promise.resolve();
      });
      const connection = connect();
      channel.received(connection, hello(R1, R2));
      channel.received(connection, missionFinished(R2));
      channel.received(connection, missionFinished(R1));

      await wait(RETRY_MS * 3);
      expect(calls.length).toBeGreaterThanOrEqual(2);
      expect(new Set(calls)).toEqual(new Set(['hello']));
      expect(connection.closedWith).toBeUndefined();
      expect(connections.holderOf(R1)).toBe(connection);

      databaseIsDown = false;
      await wait(RETRY_MS * 3);
      expect(calls.filter((call) => call !== 'hello')).toEqual([R2, R1]);
      const afterSuccess = calls.length;
      await wait(RETRY_MS * 2);
      expect(calls).toHaveLength(afterSuccess);
      // The class of the error only: its message may hold internals.
      expect(logger.error).toHaveBeenCalledWith(
        { event: 'hello', error_type: 'Error' },
        expect.any(String),
      );
      expect(JSON.stringify(logger.error.mock.calls)).not.toContain('db-7');
    });

    it('repeats a mission_finished too', async () => {
      const { channel, connect, missionFinishedCall } = setup();
      missionFinishedCall.mockRejectedValueOnce(failure);
      const connection = connect();
      channel.received(connection, hello(R1));
      channel.received(connection, missionFinished(R1));

      await wait(RETRY_MS * 3);

      expect(missionFinishedCall).toHaveBeenCalledTimes(2);
      expect(connection.closedWith).toBeUndefined();
    });

    it('never delays the answer to a command', async () => {
      const { channel, connect, robotsReported, receiveAnswer } = setup();
      robotsReported.mockRejectedValue(failure);
      const connection = connect();
      channel.received(connection, hello(R1));
      await settle();

      channel.received(connection, commandResult(R1));

      expect(receiveAnswer).toHaveBeenCalledTimes(1);
      channel.disconnected(connection);
    });

    it('drops the waiting messages when the connection closes', async () => {
      const { channel, connect, robotsReported, missionFinishedCall } = setup();
      robotsReported.mockRejectedValue(failure);
      const connection = connect();
      channel.received(connection, hello(R1));
      channel.received(connection, missionFinished(R1));
      await settle();
      const callsBefore = robotsReported.mock.calls.length;

      channel.disconnected(connection);
      await wait(RETRY_MS * 3);

      expect(robotsReported).toHaveBeenCalledTimes(callsBefore);
      expect(missionFinishedCall).not.toHaveBeenCalled();
    });

    it('does not repeat an old report about a robot that moved to another connection', async () => {
      const { channel, connect, robotsReported, reported } = setup();
      robotsReported.mockRejectedValueOnce(failure);
      const [old, current] = [connect(), connect()];
      channel.received(old, hello(R1, R2));
      await settle();
      channel.received(current, hello(R1));

      await wait(RETRY_MS * 3);

      expect(reported()).toEqual([[R1, R2], [R1], [R2]]);
    });
  });

  it('closes a connection that sends faster than its messages are handled', async () => {
    const { channel, connect, listener } = setup();
    listener.robotsReported.mockReturnValue(new Promise(() => undefined));
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    for (let i = 0; i <= MAX_WAITING_MESSAGES; i += 1) {
      channel.received(connection, missionFinished(R1));
    }

    expect(connection.closedWith).toBe('TOO_MANY_MESSAGES');
  });

  it('works without a listener (no missions module yet)', async () => {
    const { connections, robots, logger } = setup();
    const channel = new RobotChannelService(
      connections,
      robots,
      { receiveAnswer: jest.fn() },
      { receiveState: jest.fn() },
      logger,
      { commandMs: 30, helloMs: 30, retryMs: RETRY_MS },
      () => NOW,
    );
    const connection = new FakeRobotConnection();
    channel.connected(connection);

    channel.received(connection, hello(R1));
    channel.received(connection, missionFinished(R1));
    await settle();

    expect(connection.closedWith).toBeUndefined();
    channel.disconnected(connection);
  });
});

describe('RobotChannelService: driving_state', () => {
  it('passes the states on at once while the listener is stuck, and stays open', async () => {
    const { channel, connect, listener, receiveState } = setup();
    listener.robotsReported.mockReturnValue(new Promise(() => undefined));
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    for (let i = 0; i <= MAX_WAITING_MESSAGES; i += 1) {
      channel.received(connection, drivingState(R1));
    }

    expect(receiveState).toHaveBeenCalledTimes(MAX_WAITING_MESSAGES + 1);
    expect(receiveState.mock.calls[0]?.[0]).toMatchObject({ robotId: R1, sessionId: SESSION });
    expect(connection.closedWith).toBeUndefined();
  });

  it('ignores the state of a robot that the connection does not hold, without a log line', async () => {
    const { channel, connect, logger, receiveState } = setup();
    const connection = connect();
    channel.received(connection, hello(R1));
    await settle();

    channel.received(connection, drivingState(R2));

    expect(receiveState).not.toHaveBeenCalled();
    expect(logger.warn).not.toHaveBeenCalled();
  });
});
