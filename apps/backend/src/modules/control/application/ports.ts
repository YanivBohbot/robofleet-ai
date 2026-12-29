import type { CommandRejectionReason, MissionFinished, RobotReport } from '../domain/robot-message';
import type { RobotCommand } from '../domain/robot-command';

/**
 * Ports of the control module. The application layer depends on these interfaces only;
 * ControlModule wires the adapters with the tokens below.
 */

/** Which robots exist. Implemented by the composition root with the fleet registry (src/wiring). */
export interface RegisteredRobots {
  isRegistered(robotId: string): Promise<boolean>;
  /** The robots of the list that are registered. */
  registeredAmong(robotIds: readonly string[]): Promise<Set<string>>;
}

export type ChannelAccessDecision =
  | 'ALLOWED'
  /** No valid token (HTTP 401). */
  | 'UNAUTHENTICATED'
  /** A valid token of another account (HTTP 403). */
  | 'FORBIDDEN';

/** Who may open the robot channel. Implemented by the composition root with the auth module. */
export interface RobotChannelAccess {
  check(accessToken: string): Promise<ChannelAccessDecision>;
}

export type CloseReason = 'INVALID_MESSAGE' | 'NO_HELLO' | 'TOO_MANY_MESSAGES';

/** One open connection of a simulator (later: of the Robotics Gateway), without any WebSocket type. */
export interface RobotConnection {
  send(message: string): void;
  close(reason: CloseReason): void;
}

/** One row of `control.commands`: who asked what, when, for which robot. */
export interface CommandRecord {
  commandId: string;
  robotId: string;
  type: RobotCommand['type'];
  missionId: string | null;
  /** The manual driving session (ADR-0027). */
  sessionId: string | null;
  requestedBy: string;
  requestedAt: Date;
}

export interface AnswerRecord {
  commandId: string;
  robotId: string;
  result: 'ACCEPTED' | 'REJECTED';
  reason: CommandRejectionReason | null;
  answeredAt: Date;
}

/** How a command ended without an answer of the robot (see CommandOutcome). */
export type NoAnswerResult = 'NOT_CONFIRMED' | 'NOT_CONNECTED' | 'SUPERSEDED';

/** The commands' audit trail. The control module is its only writer. Any call may fail or time out. */
export interface CommandRepository {
  /** Stores a new command, with the result PENDING. */
  create(record: CommandRecord): Promise<void>;
  /** The robot's answer. It also replaces NOT_CONFIRMED (a late answer), but never another answer. */
  saveAnswer(answer: AnswerRecord): Promise<void>;
  /** The command got no answer. Does nothing if an answer was stored in the meantime. */
  saveNoAnswer(commandId: string, result: NoAnswerResult): Promise<void>;
}

/**
 * Told about what robots report on the channel. The mission module implements it
 * (src/wiring/robot-missions.ts).
 * Each call is awaited, one at a time per connection. If it throws, the same call is repeated every
 * few seconds until it succeeds or the connection closes, and the next ones wait. So a call must:
 * - be safe to repeat;
 * - end by itself: one that never settles blocks the next ones (not the commands).
 */
export interface RobotListener {
  /**
   * After every `hello`, also a repeated one on the same connection, with the registered robots it
   * listed. `receivedAt`: a mission accepted after this time is not in the report.
   */
  robotsReported(robots: readonly RobotReport[], receivedAt: Date): Promise<void>;
  missionFinished(mission: MissionFinished): Promise<void>;
}

/** Nest's Logger fits. A port, so that the application layer does not import Nest. */
export interface ControlLogger {
  log(details: object, message: string): void;
  warn(details: object, message: string): void;
  error(details: object, message: string): void;
}

/** Current time. A port so tests control it. */
export type Clock = () => Date;

/** The waiting times, injected so that tests do not wait for seconds. */
export interface ControlTimeouts {
  /** How long a command is valid, and how long the backend waits for its answer (ADR-0026). */
  commandMs: number;
  /** Time a new connection has to send its first `hello`. */
  helloMs: number;
  /** Pause before a message that could not be handled is tried again. */
  retryMs: number;
}

export const CONTROL_REGISTERED_ROBOTS = Symbol('CONTROL_REGISTERED_ROBOTS');
export const ROBOT_CHANNEL_ACCESS = Symbol('ROBOT_CHANNEL_ACCESS');
export const COMMAND_REPOSITORY = Symbol('COMMAND_REPOSITORY');
export const CONTROL_CLOCK = Symbol('CONTROL_CLOCK');
export const CONTROL_TIMEOUTS = Symbol('CONTROL_TIMEOUTS');
