/**
 * Driving one robot by hand (/api/v1/robots/{robot_id}/manual-control, ADR-0027): take control,
 * send motion orders, release. Only ADMIN and FLEET_OPERATOR may: the backend enforces it.
 */
import type { JsonResponse } from './http';
import { robotPath } from './robots';
import { ContractError, isRecord, isUuid, oneOf, parsePose, type Pose } from './types';

/** Speeds in the robot's own frame (REP-103): forward and left (counter-clockwise) are positive. */
export interface Motion {
  linear_mps: number;
  angular_radps: number;
}

/** openapi `DriveOrder`. */
export interface DriveOrder extends Motion {
  sequence: number;
}

export interface Velocity {
  linear_x_mps: number;
  angular_z_radps: number;
}

/**
 * openapi `DrivingState`: the last report of the robot. It can be older than the order it answers:
 * `last_sequence` is the last order that the robot accepted.
 */
export interface DrivingState {
  state: 'DRIVING' | 'HALTED' | null;
  last_sequence: number | null;
  pose: Pose | null;
  velocity: Velocity | null;
}

export function takeControlPath(robotId: string): string {
  return robotPath(robotId, '/manual-control');
}

export function drivingSessionPath(
  robotId: string,
  sessionId: string,
  action: 'drive' | 'release',
): string {
  if (!isUuid(sessionId)) {
    throw new ContractError('session_id');
  }
  return `${takeControlPath(robotId)}/${sessionId}/${action}`;
}

/** The id of the new session. Throws unless a 201 names this robot. */
export function parseTakenSession({ status, body }: JsonResponse, robotId: string): string {
  if (status !== 201 || !isRecord(body) || body.robot_id !== robotId || !isUuid(body.session_id)) {
    throw new ContractError('driving session');
  }
  return body.session_id;
}

/** Throws unless a 200 names this session of this robot. */
export function checkReleased(
  { status, body }: JsonResponse,
  robotId: string,
  sessionId: string,
): void {
  if (
    status !== 200 ||
    !isRecord(body) ||
    body.robot_id !== robotId ||
    body.session_id !== sessionId
  ) {
    throw new ContractError('release answer');
  }
}

function parseLastSequence(value: unknown): number | null {
  if (value === null) {
    return null;
  }
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0) {
    throw new ContractError('last_sequence');
  }
  return value;
}

function isFiniteNumber(value: unknown): value is number {
  return typeof value === 'number' && Number.isFinite(value);
}

function parseVelocity(value: unknown): Velocity | null {
  if (value === null) {
    return null;
  }
  if (
    !isRecord(value) ||
    !isFiniteNumber(value.linear_x_mps) ||
    !isFiniteNumber(value.angular_z_radps)
  ) {
    throw new ContractError('velocity');
  }
  return { linear_x_mps: value.linear_x_mps, angular_z_radps: value.angular_z_radps };
}

export function parseDrivingState(value: unknown): DrivingState {
  if (!isRecord(value)) {
    throw new ContractError('driving state');
  }
  if (value.state !== null && !oneOf(['DRIVING', 'HALTED'] as const, value.state)) {
    throw new ContractError('state');
  }
  return {
    state: value.state,
    last_sequence: parseLastSequence(value.last_sequence),
    pose: parsePose(value.pose),
    velocity: parseVelocity(value.velocity),
  };
}
