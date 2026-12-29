import { withTimeout } from '../../../common/async/with-timeout';
import {
  InvalidRobotMessageError,
  parseRobotMessage,
  type CommandAnswer,
  type MissionFinished,
  type RobotMessage,
  type RobotReport,
} from '../domain/robot-message';
import type {
  Clock,
  CloseReason,
  ControlLogger,
  ControlTimeouts,
  RegisteredRobots,
  RobotConnection,
  RobotListener,
} from './ports';
import type { ManualDrivingService } from './manual-driving.service';
import type { RobotCommandService } from './robot-command.service';
import type { RobotConnections } from './robot-connections';

/**
 * Messages of one connection that may wait for the previous ones. A `hello` holds 1000 robots at
 * most, each with one mission, so an honest simulator stays far below.
 */
export const MAX_WAITING_MESSAGES = 2000;

/** Until a module calls `setListener`, nobody needs the robots' reports. */
const NO_LISTENER: RobotListener = {
  robotsReported: () => Promise.resolve(),
  missionFinished: () => Promise.resolve(),
};

interface ConnectionState {
  saidHello: boolean;
  helloTimer: NodeJS.Timeout;
  /** The end of the last message to handle: the next one starts after it. */
  lastWork: Promise<void>;
  waitingMessages: number;
}

/**
 * What the backend does with the robots' messages (ADR-0026). The WebSocket gateway has already
 * checked who is connecting; this class knows nothing about WebSocket.
 */
export class RobotChannelService {
  /** A connection that is not in this map is closed: its messages are ignored. */
  private readonly openConnections = new Map<RobotConnection, ConnectionState>();
  private listener = NO_LISTENER;

  constructor(
    private readonly connections: RobotConnections,
    private readonly robots: RegisteredRobots,
    private readonly commands: Pick<RobotCommandService, 'receiveAnswer'>,
    private readonly driving: Pick<ManualDrivingService, 'receiveState'>,
    private readonly logger: ControlLogger,
    private readonly timeouts: ControlTimeouts,
    private readonly now: Clock,
  ) {}

  /**
   * To call once, at startup, from the composition root. A setter and not a constructor argument,
   * because the missions module needs RobotCommandService and this class needs the missions module.
   */
  setListener(listener: RobotListener): void {
    this.listener = listener;
  }

  connected(connection: RobotConnection): void {
    const helloTimer = setTimeout(() => {
      this.logger.warn({}, 'Robot channel closed: no hello in time');
      this.close(connection, 'NO_HELLO');
    }, this.timeouts.helloMs);
    this.openConnections.set(connection, {
      saidHello: false,
      helloTimer,
      lastWork: Promise.resolve(),
      waitingMessages: 0,
    });
  }

  disconnected(connection: RobotConnection): void {
    clearTimeout(this.openConnections.get(connection)?.helloTimer);
    this.openConnections.delete(connection);
    this.connections.release(connection);
  }

  received(connection: RobotConnection, text: string): void {
    const state = this.openConnections.get(connection);
    if (state === undefined) {
      return;
    }
    const message = this.parse(text, state);
    if (message === undefined) {
      this.close(connection, 'INVALID_MESSAGE');
      return;
    }
    switch (message.event) {
      case 'hello': {
        state.saidHello = true;
        clearTimeout(state.helloTimer);
        this.handleHello(connection, state, message.robots);
        break;
      }
      case 'mission_finished':
        this.handleInOrder(connection, state, 'mission_finished', () =>
          this.handleMissionFinished(connection, message.mission),
        );
        break;
      case 'command_result':
        // At once: an operator waits for it, and it must not queue behind a slow listener.
        this.handleAnswer(connection, message.answer);
        break;
      case 'driving_state':
        // At once too: at 10 per second, they would fill the queue behind a slow database. And no
        // warning for a robot of another connection, which would come 10 times per second.
        if (this.connections.holderOf(message.report.robotId) === connection) {
          this.driving.receiveState(message.report);
        }
        break;
    }
  }

  /** Returns undefined, and logs which rule failed, when the message is not acceptable. */
  private parse(text: string, state: ConnectionState): RobotMessage | undefined {
    try {
      const message = parseRobotMessage(text);
      if (message.event !== 'hello' && !state.saidHello) {
        throw new InvalidRobotMessageError('the first message must be hello');
      }
      return message;
    } catch (error) {
      if (!(error instanceof InvalidRobotMessageError)) {
        throw error;
      }
      this.logger.warn({ problem: error.message }, 'Robot channel closed: invalid message');
      return undefined;
    }
  }

  /**
   * Two steps. The robots become reachable at once, even while older messages wait, because an
   * emergency stop must not depend on the listener. The listener is told in order.
   */
  private handleHello(
    connection: RobotConnection,
    state: ConnectionState,
    reports: readonly RobotReport[],
  ): void {
    const receivedAt = this.now();
    const helloNumber = this.connections.nextHelloNumber();
    const attached = this.retryWhileOpen(connection, 'hello', () =>
      this.attachRobots(connection, reports, helloNumber),
    );
    this.handleInOrder(connection, state, 'hello', async () => {
      await attached;
      // Checked again on every attempt: a robot may have moved to another connection meanwhile.
      const held = reports.filter(
        ({ robotId }) => this.connections.holderOf(robotId) === connection,
      );
      if (held.length > 0) {
        await this.listener.robotsReported(held, receivedAt);
      }
    });
  }

  /** One message at a time per connection: the next ones wait until this one succeeds. */
  private handleInOrder(
    connection: RobotConnection,
    state: ConnectionState,
    event: string,
    handle: () => Promise<void>,
  ): void {
    if (state.waitingMessages >= MAX_WAITING_MESSAGES) {
      this.logger.warn({}, 'Robot channel closed: too many messages waiting');
      this.close(connection, 'TOO_MANY_MESSAGES');
      return;
    }
    state.waitingMessages += 1;
    state.lastWork = state.lastWork.then(async () => {
      await this.retryWhileOpen(connection, event, handle);
      state.waitingMessages -= 1;
    });
  }

  /**
   * Repeats a failing step until it succeeds or the connection closes. It never closes the
   * connection itself: with the database down the robot could not reconnect, so nobody could stop
   * it. Once closed, the step is dropped: the next hello repairs the state. Never rejects.
   */
  private async retryWhileOpen(
    connection: RobotConnection,
    event: string,
    step: () => Promise<void>,
  ): Promise<void> {
    while (this.openConnections.has(connection)) {
      try {
        await step();
        return;
      } catch (error) {
        const errorType = error instanceof Error ? error.name : typeof error;
        this.logger.error(
          { event, error_type: errorType },
          'Robot message not handled: it will be tried again',
        );
        await new Promise((resolve) => {
          // unref: a pending retry must not keep the process alive at shutdown.
          setTimeout(resolve, this.timeouts.retryMs).unref();
        });
      }
    }
  }

  private async attachRobots(
    connection: RobotConnection,
    reports: readonly RobotReport[],
    helloNumber: number,
  ): Promise<void> {
    const registered = await this.findRegistered(connection, reports);
    if (!this.openConnections.has(connection)) {
      return; // Closed during the lookup: its robots must not become reachable.
    }
    const takenOver: string[] = [];
    for (const robotId of registered) {
      const holder = this.connections.holderOf(robotId);
      this.connections.attach(robotId, connection, helloNumber);
      if (holder !== undefined && this.connections.holderOf(robotId) !== holder) {
        takenOver.push(robotId);
      }
    }
    if (takenOver.length > 0) {
      // Normal after a cut that the old connection has not noticed yet, suspicious otherwise.
      this.logger.warn(
        { robot_ids: takenOver.slice(0, 10), count: takenOver.length },
        'Robots taken over from another open connection',
      );
    }
    this.logger.log({ robots: registered.size }, 'Robots connected to the command channel');
  }

  /** Asks the registry only about new robots, so a repeated hello works without the database. */
  private async findRegistered(
    connection: RobotConnection,
    reports: readonly RobotReport[],
  ): Promise<Set<string>> {
    const robotIds = reports.map((report) => report.robotId);
    const known = robotIds.filter((id) => this.connections.holderOf(id) === connection);
    const newIds = robotIds.filter((id) => this.connections.holderOf(id) !== connection);
    if (newIds.length === 0) {
      return new Set(known);
    }
    // A lookup that hangs must fail, so that it is tried again.
    const registered = await withTimeout(
      this.robots.registeredAmong(newIds),
      this.timeouts.helloMs,
    );
    const unknown = newIds.filter((id) => !registered.has(id));
    if (unknown.length > 0) {
      this.logger.warn(
        { robot_ids: unknown.slice(0, 10), count: unknown.length },
        'Robots of a hello are not registered: ignored',
      );
    }
    return new Set([...known, ...registered]);
  }

  private async handleMissionFinished(
    connection: RobotConnection,
    mission: MissionFinished,
  ): Promise<void> {
    if (this.holds(connection, mission.robotId, 'mission_finished')) {
      await this.listener.missionFinished(mission);
    }
  }

  private handleAnswer(connection: RobotConnection, answer: CommandAnswer): void {
    if (this.holds(connection, answer.robotId, 'command_result')) {
      this.commands.receiveAnswer(answer);
    }
  }

  private holds(connection: RobotConnection, robotId: string, event: string): boolean {
    if (this.connections.holderOf(robotId) === connection) {
      return true;
    }
    this.logger.warn(
      { robot_id: robotId, event },
      'Message about a robot that this connection does not hold: ignored',
    );
    return false;
  }

  private close(connection: RobotConnection, reason: CloseReason): void {
    this.disconnected(connection);
    connection.close(reason);
  }
}
