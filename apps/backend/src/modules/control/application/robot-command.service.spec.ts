import {
  FakeRegisteredRobots,
  FakeRobotConnection,
  InMemoryCommandRepository,
  settle,
} from '../../../../test/fakes/robot-control';
import { CommandNotSentError, UnknownRobotError } from '../domain/errors';
import type { RobotCommand } from '../domain/robot-command';
import type { CommandAnswer } from '../domain/robot-message';
import { RobotCommandService } from './robot-command.service';
import { RobotConnections } from './robot-connections';

const ROBOT = 'rbt-sim-amr-0001';
const OPERATOR = '11111111-1111-4111-8111-111111111111';
const MISSION = '0193b0a0-0000-7000-8000-0000000000aa';
/** Long enough for a few event-loop turns on a busy machine, short for the timeout tests. */
const COMMAND_TIMEOUT_MS = 200;
const NOW = new Date('2026-12-28T10:00:00.000Z');
const STOP: RobotCommand = { type: 'EMERGENCY_STOP' };
const START: RobotCommand = {
  type: 'START_MISSION',
  missionId: MISSION,
  target: { xM: 30, yM: 20 },
};

function setup(options: { connected?: boolean } = {}) {
  const connections = new RobotConnections();
  const repository = new InMemoryCommandRepository();
  const robots = new FakeRegisteredRobots();
  robots.robotIds.add(ROBOT);
  const logger = { log: jest.fn(), warn: jest.fn(), error: jest.fn() };
  const service = new RobotCommandService(
    connections,
    repository,
    robots,
    logger,
    { commandMs: COMMAND_TIMEOUT_MS, helloMs: 30, retryMs: 30 },
    () => NOW,
  );
  const connection = new FakeRobotConnection();
  if (options.connected ?? true) {
    connections.attach(ROBOT, connection, connections.nextHelloNumber());
  }
  /** The robot answers each command at once. */
  const robotAnswers = (answer: Pick<CommandAnswer, 'result' | 'reason'>) => {
    connection.onCommand = (sent) => {
      service.receiveAnswer({ commandId: sent.command_id, robotId: sent.robot_id, ...answer });
    };
  };
  const onlyRow = () => {
    expect(repository.rows.size).toBe(1);
    return [...repository.rows.values()][0];
  };
  return { service, connections, connection, repository, robots, logger, robotAnswers, onlyRow };
}

describe('RobotCommandService.send', () => {
  it('sends the command with a 2 s style expiry and returns ACCEPTED', async () => {
    const { service, connection, robotAnswers, onlyRow } = setup();
    robotAnswers({ result: 'ACCEPTED', reason: null });

    const outcome = await service.send(ROBOT, START, OPERATOR);

    expect(outcome).toEqual({ commandId: expect.any(String) as string, result: 'ACCEPTED' });
    expect(connection.commands).toEqual([
      {
        command_id: outcome.commandId,
        robot_id: ROBOT,
        type: 'START_MISSION',
        expires_at: '2026-12-28T10:00:00.200Z',
        mission_id: MISSION,
        target: { x_m: 30, y_m: 20 },
      },
    ]);
    expect(onlyRow()).toEqual({
      commandId: outcome.commandId,
      robotId: ROBOT,
      type: 'START_MISSION',
      missionId: MISSION,
      sessionId: null,
      requestedBy: OPERATOR,
      requestedAt: NOW,
      result: 'ACCEPTED',
      reason: null,
      answeredAt: NOW,
    });
  });

  it('sends and stores the session of a manual driving command', async () => {
    const { service, connection, robotAnswers, onlyRow } = setup();
    robotAnswers({ result: 'ACCEPTED', reason: null });
    const sessionId = '0193b0a0-0000-7000-8000-0000000000bb';

    await service.send(ROBOT, { type: 'START_MANUAL', sessionId }, OPERATOR);

    expect(connection.commands[0]).toMatchObject({ type: 'START_MANUAL', session_id: sessionId });
    expect(onlyRow()).toMatchObject({ type: 'START_MANUAL', missionId: null, sessionId });
  });

  it("returns and stores the robot's refusal with its reason", async () => {
    const { service, robotAnswers, onlyRow } = setup();
    robotAnswers({ result: 'REJECTED', reason: 'low_battery' });

    expect(await service.send(ROBOT, START, OPERATOR)).toMatchObject({
      result: 'REJECTED',
      reason: 'low_battery',
    });
    expect(onlyRow()).toMatchObject({ result: 'REJECTED', reason: 'low_battery' });
  });

  it('returns NOT_CONFIRMED without an answer in time, and never sends again', async () => {
    const { service, connection, onlyRow } = setup();

    expect(await service.send(ROBOT, START, OPERATOR)).toMatchObject({ result: 'NOT_CONFIRMED' });

    expect(connection.commands).toHaveLength(1);
    expect(onlyRow()).toMatchObject({ result: 'NOT_CONFIRMED', answeredAt: null });
  });

  it('stores a late answer in the row', async () => {
    const { service, onlyRow } = setup();
    const { commandId } = await service.send(ROBOT, START, OPERATOR);

    service.receiveAnswer({ commandId, robotId: ROBOT, result: 'ACCEPTED', reason: null });
    await settle();

    expect(onlyRow()).toMatchObject({ result: 'ACCEPTED', answeredAt: NOW });
  });

  it("ignores another robot's answer to the command", async () => {
    const { service, connection, onlyRow, logger } = setup();
    connection.onCommand = (sent) => {
      service.receiveAnswer({
        commandId: sent.command_id,
        robotId: 'rbt-sim-amr-0002',
        result: 'ACCEPTED',
        reason: null,
      });
    };

    expect(await service.send(ROBOT, STOP, OPERATOR)).toMatchObject({ result: 'NOT_CONFIRMED' });
    await settle();
    expect(onlyRow()).toMatchObject({ result: 'NOT_CONFIRMED' });
    expect(logger.warn).toHaveBeenCalled();
  });

  it('returns NOT_CONNECTED for a registered robot without a connection, and stores it', async () => {
    const { service, connection, onlyRow } = setup({ connected: false });

    expect(await service.send(ROBOT, STOP, OPERATOR)).toMatchObject({ result: 'NOT_CONNECTED' });

    await settle();
    expect(connection.commands).toEqual([]);
    expect(onlyRow()).toMatchObject({ result: 'NOT_CONNECTED' });
  });

  it('stores the answer of a robot that connects just before the command is sent', async () => {
    const { service, connections, connection, repository, robotAnswers, onlyRow } = setup({
      connected: false,
    });
    robotAnswers({ result: 'ACCEPTED', reason: null });
    const create = repository.create.bind(repository);
    repository.create = async (record) => {
      await create(record);
      connections.attach(ROBOT, connection, connections.nextHelloNumber());
    };

    expect(await service.send(ROBOT, START, OPERATOR)).toMatchObject({ result: 'ACCEPTED' });
    expect(onlyRow()).toMatchObject({ result: 'ACCEPTED' });
  });

  it('rejects an unknown robot and stores nothing', async () => {
    const { service, repository } = setup({ connected: false });

    await expect(service.send('rbt-ghost', STOP, OPERATOR)).rejects.toBeInstanceOf(
      UnknownRobotError,
    );
    expect(repository.rows.size).toBe(0);
  });

  it('returns NOT_CONNECTED when the connection closes while the command is being stored', async () => {
    const { service, connections, connection, repository, onlyRow } = setup();
    const create = repository.create.bind(repository);
    repository.create = async (record) => {
      await create(record);
      connections.release(connection);
    };

    expect(await service.send(ROBOT, START, OPERATOR)).toMatchObject({ result: 'NOT_CONNECTED' });
    expect(connection.commands).toEqual([]);
    expect(onlyRow()).toMatchObject({ result: 'NOT_CONNECTED' });
  });

  it('still returns ACCEPTED when only the answer could not be stored', async () => {
    const { service, repository, robotAnswers, logger } = setup();
    robotAnswers({ result: 'ACCEPTED', reason: null });
    repository.saveAnswer = () => Promise.reject(new Error('database is down'));

    expect(await service.send(ROBOT, START, OPERATOR)).toMatchObject({ result: 'ACCEPTED' });
    expect(logger.error).toHaveBeenCalledTimes(1);
  });
});

describe('RobotCommandService: an older command never follows a newer emergency stop', () => {
  /** The next stored command waits until the returned function is called; the others do not. */
  function delayNextStore(repository: InMemoryCommandRepository): () => void {
    const create = repository.create.bind(repository);
    let finish: () => void = () => undefined;
    const delay = new Promise<void>((resolve) => {
      finish = resolve;
    });
    repository.create = async (record) => {
      repository.create = create;
      await delay;
      await create(record);
    };
    return finish;
  }

  it.each<RobotCommand>([{ type: 'RESET_EMERGENCY_STOP' }, START])(
    'does not send $type when a stop was requested while it was being stored',
    async (command) => {
      const { service, connection, repository, robotAnswers } = setup();
      robotAnswers({ result: 'ACCEPTED', reason: null });
      const finishStore = delayNextStore(repository);

      const older = service.send(ROBOT, command, OPERATOR);
      expect(await service.send(ROBOT, STOP, OPERATOR)).toMatchObject({ result: 'ACCEPTED' });
      finishStore();
      const outcome = await older;

      expect(outcome.result).toBe('SUPERSEDED');
      expect(connection.commands.map((sent) => sent.type)).toEqual(['EMERGENCY_STOP']);
      expect(repository.rows.get(outcome.commandId)).toMatchObject({
        type: command.type,
        result: 'SUPERSEDED',
        answeredAt: null,
      });
    },
  );

  it('counts the stop from its request, even when its own delivery comes later', async () => {
    const { service, connections, connection, robots, repository } = setup({ connected: false });
    const isRegistered = robots.isRegistered.bind(robots);
    const older = service.send(ROBOT, START, OPERATOR);
    robots.isRegistered = async (robotId) => {
      await settle();
      await settle();
      return isRegistered(robotId);
    };
    const stop = service.send(ROBOT, STOP, OPERATOR);
    connections.attach(ROBOT, connection, connections.nextHelloNumber());

    expect(await older).toMatchObject({ result: 'SUPERSEDED' });
    await stop;
    await settle();
    expect(connection.commands.map((sent) => sent.type)).toEqual(['EMERGENCY_STOP']);
    expect(repository.rows.size).toBe(2);
  });

  it('sends a reset requested after the stop, and ignores the stop of another robot', async () => {
    const { service, connection, robots, robotAnswers } = setup();
    robotAnswers({ result: 'ACCEPTED', reason: null });
    robots.robotIds.add('rbt-other');
    await service.send(ROBOT, STOP, OPERATOR);

    const reset = service.send(ROBOT, { type: 'RESET_EMERGENCY_STOP' }, OPERATOR);
    const otherStop = service.send('rbt-other', STOP, OPERATOR);

    expect(await reset).toMatchObject({ result: 'ACCEPTED' });
    expect(await otherStop).toMatchObject({ result: 'NOT_CONNECTED' });
    expect(connection.commands.map((sent) => sent.type)).toEqual([
      'EMERGENCY_STOP',
      'RESET_EMERGENCY_STOP',
    ]);
  });
});

describe('RobotCommandService without a database', () => {
  it.each<RobotCommand>([
    START,
    { type: 'CANCEL_MISSION', missionId: MISSION },
    { type: 'RESET_EMERGENCY_STOP' },
  ])('does not send $type', async (command) => {
    const { service, connection, repository } = setup();
    repository.database = 'down';

    await expect(service.send(ROBOT, command, OPERATOR)).rejects.toBeInstanceOf(
      CommandNotSentError,
    );
    expect(connection.commands).toEqual([]);
  });

  it.each(['down', 'hanging'] as const)(
    'still sends an EMERGENCY_STOP and returns its answer (database %s)',
    async (database) => {
      const { service, connection, repository, robots, robotAnswers } = setup();
      repository.database = database;
      // The registry is in the same database: a connected robot must not need it.
      robots.database = database;
      robotAnswers({ result: 'ACCEPTED', reason: null });

      expect(await service.send(ROBOT, STOP, OPERATOR)).toMatchObject({ result: 'ACCEPTED' });
      expect(connection.commands).toHaveLength(1);
    },
  );

  it('logs the missing audit row of an EMERGENCY_STOP: who, what and the answer', async () => {
    const { service, repository, logger, robotAnswers } = setup();
    repository.database = 'down';
    robotAnswers({ result: 'ACCEPTED', reason: null });

    const { commandId } = await service.send(ROBOT, STOP, OPERATOR);
    await settle();

    const command = {
      command_id: commandId,
      robot_id: ROBOT,
      type: 'EMERGENCY_STOP',
      requested_by: OPERATOR,
    };
    expect(logger.error.mock.calls).toEqual([
      [expect.objectContaining(command), expect.stringContaining('audit row is missing')],
      [{ ...command, result: 'ACCEPTED' }, expect.any(String)],
    ]);
  });

  it.each(['down', 'hanging'] as const)(
    'says that nothing was sent when the robot is not connected (registry %s)',
    async (database) => {
      const { service, robots, logger } = setup({ connected: false });
      robots.database = database;

      await expect(service.send(ROBOT, STOP, OPERATOR)).rejects.toBeInstanceOf(CommandNotSentError);
      expect(logger.error).toHaveBeenCalledTimes(1);
      expect(logger.error).toHaveBeenCalledWith(
        expect.objectContaining({
          err: expect.any(Error) as Error,
          robot_id: ROBOT,
          type: 'EMERGENCY_STOP',
          requested_by: OPERATOR,
        }),
        expect.any(String),
      );
    },
  );
});
