import type { FailureReason, Mission, MissionState, MissionTarget } from '../domain/mission';
import type { LiveRobot, RegisteredRobot } from '../domain/robot-readiness';

/**
 * Ports of the mission module. The application layer depends on these interfaces only;
 * MissionModule wires the adapters with the tokens below.
 */

/** What a transition writes. `endedAt` goes with a final state, `startedAt` with IN_PROGRESS. */
export interface MissionChange {
  state: MissionState;
  failureReason?: FailureReason | null;
  startedAt?: Date;
  endedAt?: Date;
}

/**
 * Missions in the `mission` schema. The mission module is its only writer. Every call ends in a few
 * seconds, and rejects with MissionUnavailableError when the database does not answer.
 */
export interface MissionRepository {
  /** Rejects with RobotBusyError when the robot already has an active mission. */
  create(mission: Mission): Promise<void>;
  find(missionId: string): Promise<Mission | null>;
  /** Newest first. */
  list(query: { robotId?: string | undefined; limit: number }): Promise<Mission[]>;
  /** The ASSIGNED and IN_PROGRESS missions of these robots: at most one per robot. */
  findActive(robotIds: readonly string[]): Promise<Mission[]>;
  /**
   * Changes the mission only if it is still in one of the `from` states, in one atomic statement, so
   * two writers cannot both win. Returns the changed mission, or null when it was in another state.
   */
  change(
    missionId: string,
    from: readonly MissionState[],
    change: MissionChange,
  ): Promise<Mission | null>;
}

/** The fleet registry and the live state, implemented by the composition root (src/wiring). */
export interface MissionRobots {
  /** null: not registered. Rejects with MissionUnavailableError when the registry is down. */
  findRegistered(robotId: string): Promise<RegisteredRobot | null>;
  /** Rejects with MissionUnavailableError when the live state cannot be read. */
  readLive(robotId: string): Promise<LiveRobot>;
}

export type RobotAnswer =
  | { result: 'ACCEPTED' }
  | { result: 'REJECTED'; reason: string | null }
  /** Sent, but no answer in time. */
  | { result: 'NOT_CONFIRMED' }
  /** The next three: nothing was sent. */
  | { result: 'NOT_CONNECTED' }
  /** An emergency stop was requested meanwhile. */
  | { result: 'SUPERSEDED' }
  /** The command could not be stored. */
  | { result: 'NOT_STORED' };

/** The control module, implemented by the composition root (src/wiring). Never retried. */
export interface MissionCommands {
  /** Emergency stops requested so far for this robot. Read it when the operator's request arrives. */
  stopCount(robotId: string): number;
  /** SUPERSEDED, and nothing sent, when the robot's `stopCount` is no longer `stopCountAtRequest`. */
  start(mission: Mission, stopCountAtRequest: number): Promise<RobotAnswer>;
  cancel(mission: Mission, requestedBy: string): Promise<RobotAnswer>;
}

/** Nest's Logger fits. A port, so that the application layer does not import Nest. */
export interface MissionLogger {
  warn(details: object, message: string): void;
  error(details: object, message: string): void;
}

/** Current time. A port so tests control it. */
export type Clock = () => Date;

export interface MissionRequest {
  robotId: string;
  target: MissionTarget;
  requestedBy: string;
}

export const MISSION_REPOSITORY = Symbol('MISSION_REPOSITORY');
export const MISSION_ROBOTS = Symbol('MISSION_ROBOTS');
export const MISSION_COMMANDS = Symbol('MISSION_COMMANDS');
export const MISSION_CLOCK = Symbol('MISSION_CLOCK');
