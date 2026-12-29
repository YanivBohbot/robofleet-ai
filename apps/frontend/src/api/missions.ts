/**
 * The missions API (/api/v1/missions): send a robot to a point, follow it, cancel it. Only ADMIN
 * and FLEET_OPERATOR may send or cancel: the backend enforces it.
 */
import { ContractError, isRecord, oneOf, stringOrNull } from './types';

export const MISSION_STATES = [
  'ASSIGNED',
  'IN_PROGRESS',
  'COMPLETED',
  'FAILED',
  'CANCELLED',
] as const;
export type MissionState = (typeof MISSION_STATES)[number];

export const FAILURE_REASONS = [
  'outside_warehouse',
  'emergency_stop_active',
  'low_battery',
  'charging_or_returning',
  'another_mission_active',
  'expired',
  'invalid_command',
  'unknown_robot',
  'emergency_stop',
  'not_connected',
  'lost_by_robot',
  'manual_control_active',
] as const;
export type FailureReason = (typeof FAILURE_REASONS)[number];

/** A point in the `map` frame, in metres. */
export interface MissionTarget {
  x_m: number;
  y_m: number;
}

/** The times are the backend's wall clock, unlike the simulated `last_seen_at` of a robot. */
export interface Mission {
  mission_id: string;
  robot_id: string;
  target: MissionTarget;
  /** ASSIGNED: the robot has not confirmed the mission yet. */
  state: MissionState;
  /** One of FAILURE_REASONS. A string, so that a new reason does not break the whole list. */
  failure_reason: string | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
}

const MISSION_ID_PATTERN = /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;

function parseTarget(value: unknown): MissionTarget {
  if (
    !isRecord(value) ||
    typeof value.x_m !== 'number' ||
    typeof value.y_m !== 'number' ||
    !Number.isFinite(value.x_m) ||
    !Number.isFinite(value.y_m)
  ) {
    throw new ContractError('mission target');
  }
  return { x_m: value.x_m, y_m: value.y_m };
}

export function parseMission(value: unknown): Mission {
  if (
    !isRecord(value) ||
    typeof value.mission_id !== 'string' ||
    typeof value.robot_id !== 'string' ||
    typeof value.created_at !== 'string'
  ) {
    throw new ContractError('mission');
  }
  if (!oneOf(MISSION_STATES, value.state)) {
    throw new ContractError('mission state');
  }
  return {
    mission_id: value.mission_id,
    robot_id: value.robot_id,
    target: parseTarget(value.target),
    state: value.state,
    failure_reason: stringOrNull(value.failure_reason, 'failure_reason'),
    created_at: value.created_at,
    started_at: stringOrNull(value.started_at, 'started_at'),
    ended_at: stringOrNull(value.ended_at, 'ended_at'),
  };
}

export function parseMissionList(value: unknown): Mission[] {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    throw new ContractError('mission list');
  }
  return value.items.map(parseMission);
}

export function isActiveMission(mission: Mission): boolean {
  return mission.state === 'ASSIGNED' || mission.state === 'IN_PROGRESS';
}

/** Ids come from API payloads, which are untrusted: only a UUID goes into a path. */
export function cancelMissionPath(missionId: string): string {
  if (!MISSION_ID_PATTERN.test(missionId)) {
    throw new ContractError('mission_id');
  }
  return `/api/v1/missions/${missionId}/cancel`;
}
