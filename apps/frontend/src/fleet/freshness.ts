import type { RobotLiveState } from '../api/types';

/**
 * Staleness on the SIMULATED clock. `last_seen_at` is the simulator's clock (its scenario epoch is
 * 2026-01-01), not wall-clock time, so it is never compared with Date.now(). A robot's age is
 * measured against the newest `last_seen_at` in the same snapshot instead. When the whole fleet goes
 * silent together this lag stops growing: only the connectivity sent by the backend (STALE,
 * OFFLINE) shows it, see noRobotIsSending.
 */

/** A robot this far behind the newest robot in the snapshot is flagged as possibly stale. */
export const POSSIBLY_STALE_AFTER_S = 5;

function parseTime(value: string | null): number | null {
  if (value === null) {
    return null;
  }
  const ms = Date.parse(value);
  return Number.isNaN(ms) ? null : ms;
}

/** Newest `last_seen_at` of the snapshot in epoch ms, or null when no robot reported yet. */
export function newestSeenAtMs(items: readonly RobotLiveState[]): number | null {
  let newest: number | null = null;
  for (const item of items) {
    const ms = parseTime(item.last_seen_at);
    if (ms !== null && (newest === null || ms > newest)) {
      newest = ms;
    }
  }
  return newest;
}

/** True when robots have reported before but none is online now. False if none ever reported. */
export function noRobotIsSending(items: readonly RobotLiveState[]): boolean {
  return (
    items.some((robot) => robot.last_seen_at !== null) &&
    !items.some((robot) => robot.connectivity === 'ONLINE')
  );
}

/** Seconds this robot is behind the newest one; null when either time is unknown. */
export function lagSeconds(robot: RobotLiveState, newestMs: number | null): number | null {
  const ms = parseTime(robot.last_seen_at);
  if (ms === null || newestMs === null) {
    return null;
  }
  return Math.max(0, (newestMs - ms) / 1000);
}

export function isPossiblyStale(lagS: number | null): boolean {
  return lagS !== null && lagS > POSSIBLY_STALE_AFTER_S;
}

/** "newest", "2.5 s behind", "1 min 12 s behind", or "no data". */
export function formatLag(lagS: number | null): string {
  if (lagS === null) {
    return 'no data';
  }
  if (lagS < 0.05) {
    return 'newest';
  }
  if (lagS < 60) {
    return `${lagS.toFixed(1)} s behind`;
  }
  const minutes = Math.floor(lagS / 60);
  const seconds = Math.round(lagS - minutes * 60);
  return `${String(minutes)} min ${String(seconds)} s behind`;
}
