import type { LiveHashV1 } from './live-hash';

/**
 * The live-state domain (plain TypeScript, no framework): the latest known state of one robot, as
 * the dashboard reads it. Field names are camelCase here; the HTTP adapter maps them to the
 * contract's snake_case (docs/contracts/openapi.yaml `RobotLiveState`).
 */

/** `ConnectivityState` in common.v1.schema.json and `RobotLiveState.connectivity` in openapi.yaml. */
export const CONNECTIVITY_STATES = ['UNKNOWN', 'ONLINE', 'STALE', 'OFFLINE'] as const;
export type ConnectivityState = (typeof CONNECTIVITY_STATES)[number];

/**
 * A robot stored as ONLINE is reported as STALE when its last write is older than this. The worker
 * writes a live robot about every 0.5 s and marks a silent one STALE after 3 s, so 10 s without a
 * write means that nobody updates the state any more (the worker stopped).
 */
const ONLINE_EXPIRES_AFTER_MS = 10_000;

/** `OperationalStatus` in common.v1.schema.json. */
export const OPERATIONAL_STATUSES = [
  'IDLE',
  'MOVING',
  'EXECUTING_MISSION',
  'CHARGING',
  'ERROR',
  'EMERGENCY_STOPPED',
  'MAINTENANCE',
] as const;
export type OperationalStatus = (typeof OPERATIONAL_STATUSES)[number];

/** `RobotId` in openapi.yaml (same pattern as the fleet module's, which owns robot ids). */
export const ROBOT_ID_PATTERN = /^rbt-[a-z0-9-]{1,40}$/;

/** `SiteId` in openapi.yaml: ASCII only, so control characters and NUL never reach a store. */
export const SITE_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;

/** A pose in the `map` frame (REP-103). */
export interface Pose2D {
  frameId: 'map';
  xM: number;
  yM: number;
  yawRad: number;
}

/** null = unknown: never reported yet, or the sensor is faulted (the worker deleted the field). */
export interface RobotLiveState {
  robotId: string;
  connectivity: ConnectivityState;
  operationalStatus: OperationalStatus | null;
  pose: Pose2D | null;
  batteryPercentage: number | null;
  charging: boolean | null;
  temperatureC: number | null;
  missionId: string | null;
  missionProgressPercent: number | null;
  /** RFC 3339 UTC, as the worker wrote it. null when nothing was ever received. */
  lastSeenAt: string | null;
}

/** A registered robot with no usable live state (no hash yet, or an invalid one). */
export function unknownLiveState(robotId: string): RobotLiveState {
  return {
    robotId,
    connectivity: 'UNKNOWN',
    operationalStatus: null,
    pose: null,
    batteryPercentage: null,
    charging: null,
    temperatureC: null,
    missionId: null,
    missionProgressPercent: null,
    lastSeenAt: null,
  };
}

/** A decimal string the validator accepted (finite) -> number; absent -> null. */
function decimal(value: string | undefined): number | null {
  return value === undefined ? null : Number(value);
}

function connectivityOf(hash: LiveHashV1, now: Date): ConnectivityState {
  // `updated_at` is the worker's wall clock. `last_seen_at` is simulated time: never compare it with `now`.
  const sinceLastWriteMs = now.getTime() - Date.parse(hash.updated_at);
  if (hash.connectivity === 'ONLINE' && sinceLastWriteMs > ONLINE_EXPIRES_AFTER_MS) {
    return 'STALE';
  }
  return hash.connectivity ?? 'UNKNOWN';
}

/**
 * Maps a VALIDATED live.v1 hash (validateLiveHash) to the domain value. `hash` null means the
 * robot has no usable hash. The pose is all or nothing: a partial pose is unknown, not a guess.
 */
export function toRobotLiveState(
  robotId: string,
  hash: LiveHashV1 | null,
  now: Date,
): RobotLiveState {
  if (hash === null) {
    return unknownLiveState(robotId);
  }
  const { x_m: x, y_m: y, yaw_rad: yaw } = hash;
  return {
    robotId,
    connectivity: connectivityOf(hash, now),
    operationalStatus: hash.operational_status ?? null,
    pose:
      x !== undefined && y !== undefined && yaw !== undefined
        ? { frameId: 'map', xM: Number(x), yM: Number(y), yawRad: Number(yaw) }
        : null,
    batteryPercentage: decimal(hash.battery_percentage),
    charging: hash.charging === undefined ? null : hash.charging === 'true',
    temperatureC: decimal(hash.temperature_c),
    missionId: hash.mission_id ?? null,
    missionProgressPercent: decimal(hash.mission_progress_percent),
    lastSeenAt: hash.last_seen_at,
  };
}
