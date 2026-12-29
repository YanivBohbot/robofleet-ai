import { randomUUID } from 'node:crypto';

import { withTimeout } from '../../../common/async/with-timeout';
import { CommandNotSentError, UnknownRobotError } from '../domain/errors';
import {
  missionIdOf,
  sessionIdOf,
  toCommandMessage,
  type RobotCommand,
} from '../domain/robot-command';
import type { CommandAnswer, CommandRejectionReason } from '../domain/robot-message';
import type {
  Clock,
  CommandRecord,
  CommandRepository,
  ControlLogger,
  ControlTimeouts,
  RegisteredRobots,
} from './ports';
import type { RobotConnections } from './robot-connections';

export type CommandOutcome = { commandId: string } & (
  | { result: 'ACCEPTED' }
  | { result: 'REJECTED'; reason: CommandRejectionReason | null }
  /** Sent, but no answer in time: the robot may or may not have executed it. */
  | { result: 'NOT_CONFIRMED' }
  /** No connection holds the robot: nothing was sent. */
  | { result: 'NOT_CONNECTED' }
  /** An emergency stop was requested after this command: nothing was sent. */
  | { result: 'SUPERSEDED' }
);

interface WaitingCommand {
  robotId: string;
  finish: (outcome: CommandOutcome) => void;
}

/**
 * Sends one command to a robot, waits for its answer and stores both (ADR-0026). It never sends a
 * command twice: a retry is the caller's decision.
 *
 * An EMERGENCY_STOP never waits for the database. Every other command is stored first, and is not
 * sent when it cannot be stored. So a stop can overtake an older command: that one is then dropped,
 * otherwise an older reset or mission would move the robot again after a confirmed stop.
 */
export class RobotCommandService {
  private readonly waitingCommands = new Map<string, WaitingCommand>();
  /** Per robot, how many emergency stops were requested since the backend started. */
  private readonly stopCounts = new Map<string, number>();

  constructor(
    private readonly connections: RobotConnections,
    private readonly repository: CommandRepository,
    private readonly robots: RegisteredRobots,
    private readonly logger: ControlLogger,
    private readonly timeouts: ControlTimeouts,
    private readonly now: Clock,
  ) {}

  /**
   * Throws UnknownRobotError when the robot is not registered, and CommandNotSentError when the
   * database is down (never for an EMERGENCY_STOP to a connected robot).
   *
   * A caller that awaits anything before it calls `send` reads `stopCount` first and passes it here.
   * Otherwise a stop requested during that wait would not drop the command.
   */
  async send(
    robotId: string,
    command: RobotCommand,
    requestedBy: string,
    stopCountAtRequest = this.stopCount(robotId),
  ): Promise<CommandOutcome> {
    // Before any await: the order of the requests decides, not the speed of the database.
    if (command.type === 'EMERGENCY_STOP') {
      this.stopCounts.set(robotId, this.stopCount(robotId) + 1);
    }
    if (this.connections.holderOf(robotId) === undefined) {
      // A connected robot was checked by its hello, so stopping it needs no database lookup.
      await this.checkRegistered(robotId, command, requestedBy);
    }
    const record: CommandRecord = {
      commandId: randomUUID(),
      robotId,
      type: command.type,
      missionId: missionIdOf(command),
      sessionId: sessionIdOf(command),
      requestedBy,
      requestedAt: this.now(),
    };
    const stored = this.store(record);
    if (command.type === 'EMERGENCY_STOP') {
      const outcome = await this.deliver(record, command);
      void stored.then(async (isStored) => {
        if (isStored) {
          await this.storeOutcome(record, outcome);
        } else {
          this.logOutcome(record, outcome);
        }
      });
      return outcome;
    }
    if (!(await stored)) {
      throw new CommandNotSentError();
    }
    // No await between this check and the sending in `deliver`.
    const outcome: CommandOutcome =
      this.stopCount(robotId) === stopCountAtRequest
        ? await this.deliver(record, command)
        : { commandId: record.commandId, result: 'SUPERSEDED' };
    await this.storeOutcome(record, outcome);
    return outcome;
  }

  /** An answer from the connection that holds the robot (checked by RobotChannelService). */
  receiveAnswer(answer: CommandAnswer): void {
    const { commandId, robotId, result, reason } = answer;
    const waiting = this.waitingCommands.get(commandId);
    if (waiting === undefined) {
      // Too late for the caller, but the stored row must tell what the robot did.
      void this.saveAnswer(answer);
      return;
    }
    if (waiting.robotId !== robotId) {
      this.logger.warn(
        { command_id: commandId, robot_id: robotId },
        'Command answered by another robot: ignored',
      );
      return;
    }
    waiting.finish(result === 'ACCEPTED' ? { commandId, result } : { commandId, result, reason });
  }

  /** How many emergency stops were requested for this robot since the backend started. */
  stopCount(robotId: string): number {
    return this.stopCounts.get(robotId) ?? 0;
  }

  private async checkRegistered(
    robotId: string,
    command: RobotCommand,
    requestedBy: string,
  ): Promise<void> {
    let registered: boolean;
    try {
      registered = await withTimeout(this.robots.isRegistered(robotId), this.timeouts.commandMs);
    } catch (error) {
      this.logger.error(
        { err: error, robot_id: robotId, type: command.type, requested_by: requestedBy },
        'Command not sent: the robot registry did not answer',
      );
      throw new CommandNotSentError({ cause: error });
    }
    if (!registered) {
      throw new UnknownRobotError(robotId);
    }
  }

  private deliver(record: CommandRecord, command: RobotCommand): Promise<CommandOutcome> {
    const { commandId, robotId } = record;
    const connection = this.connections.holderOf(robotId);
    if (connection === undefined) {
      return Promise.resolve({ commandId, result: 'NOT_CONNECTED' });
    }
    return new Promise((resolve) => {
      const finish = (outcome: CommandOutcome): void => {
        clearTimeout(timer);
        this.waitingCommands.delete(commandId);
        resolve(outcome);
      };
      const timer = setTimeout(() => {
        finish({ commandId, result: 'NOT_CONFIRMED' });
      }, this.timeouts.commandMs);
      // Before sending, so that no answer can arrive too early.
      this.waitingCommands.set(commandId, { robotId, finish });
      const expiresAt = new Date(this.now().getTime() + this.timeouts.commandMs);
      connection.send(toCommandMessage({ commandId, robotId, command, expiresAt }));
    });
  }

  /** Returns false, and logs who asked what, when the row could not be written. */
  private async store(record: CommandRecord): Promise<boolean> {
    try {
      await this.repository.create(record);
      return true;
    } catch (error) {
      this.logger.error(
        {
          err: error,
          ...describe(record),
        },
        'Command not stored: its audit row is missing',
      );
      return false;
    }
  }

  /** When the row is missing, the logs are the only trace of what the robot answered. */
  private logOutcome(record: CommandRecord, outcome: CommandOutcome): void {
    const reason = outcome.result === 'REJECTED' ? { reason: outcome.reason } : {};
    this.logger.error(
      { ...describe(record), result: outcome.result, ...reason },
      'Outcome of a command without an audit row',
    );
  }

  private async storeOutcome(record: CommandRecord, outcome: CommandOutcome): Promise<void> {
    const { commandId, robotId } = record;
    if (outcome.result === 'ACCEPTED' || outcome.result === 'REJECTED') {
      const reason = outcome.result === 'REJECTED' ? outcome.reason : null;
      await this.saveAnswer({ commandId, robotId, result: outcome.result, reason });
      return;
    }
    const { result } = outcome;
    await this.logFailure(commandId, () => this.repository.saveNoAnswer(commandId, result));
  }

  private saveAnswer(answer: CommandAnswer): Promise<void> {
    return this.logFailure(answer.commandId, () =>
      this.repository.saveAnswer({ ...answer, answeredAt: this.now() }),
    );
  }

  /** The robot already acted: a result that cannot be stored is logged, never thrown. */
  private async logFailure(commandId: string, save: () => Promise<void>): Promise<void> {
    try {
      await save();
    } catch (error) {
      this.logger.error({ err: error, command_id: commandId }, 'Command result not stored');
    }
  }
}

function describe(record: CommandRecord): object {
  return {
    command_id: record.commandId,
    robot_id: record.robotId,
    type: record.type,
    requested_by: record.requestedBy,
  };
}
