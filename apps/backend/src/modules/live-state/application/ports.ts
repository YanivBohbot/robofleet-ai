import type { LiveHashV1 } from '../domain/live-hash';

/**
 * Ports of the live-state module. The application layer depends on these interfaces only;
 * LiveStateModule wires the adapters with the tokens below.
 */

export interface RegisteredRobotQuery {
  siteId?: string | undefined;
  /** Maximum number of robot_ids to return. */
  limit: number;
}

/**
 * Which robots exist. The fleet registry is authoritative: a live hash for a robot it does not
 * know is never returned. Implemented outside this module (src/wiring), because a module never
 * imports another module (ADR-0002 boundaries).
 */
export interface RegisteredRobots {
  /** robot_ids of the registered robots matching the filter, ordered by robot_id, at most `limit`. */
  listIds(query: RegisteredRobotQuery): Promise<string[]>;
  isRegistered(robotId: string): Promise<boolean>;
}

/**
 * Reads the `live:v1:robot:{robot_id}` hashes, READ-ONLY (ADR-0007 exception A2: the telemetry
 * worker is the single writer).
 */
export interface LiveStateReader {
  /**
   * One entry per requested robot_id, read in one round trip. `null`: no hash, or a hash that
   * failed validation (the reader logs it). Rejects with LiveStateUnavailableError when the store
   * cannot be read.
   */
  readMany(robotIds: readonly string[]): Promise<Map<string, LiveHashV1 | null>>;
}

/** Current time. A port so tests control `generated_at` and the age of the last write. */
export type Clock = () => Date;

export const REGISTERED_ROBOTS = Symbol('REGISTERED_ROBOTS');
export const LIVE_STATE_READER = Symbol('LIVE_STATE_READER');
export const LIVE_STATE_CLOCK = Symbol('LIVE_STATE_CLOCK');
