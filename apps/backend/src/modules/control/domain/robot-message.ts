/**
 * The messages a robot sends on the command channel (ADR-0026, ADR-0027), as `{ event, data }` JSON
 * text. Contracts: hello, command.result, mission.finished and driving.state in
 * packages/event-contracts/schemas/robot-channel/.
 *
 * Robot payloads are untrusted, so every field is checked before use. The checks are written by hand
 * because the backend does not depend on Ajv (same choice as live-hash.ts);
 * robot-message.contract.spec.ts fails when a schema and this file no longer agree.
 */
export const ROBOT_ID_PATTERN = /^rbt-[a-z0-9-]{1,40}$/;
export const UUID_PATTERN =
  /^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$/;
export const MAX_ROBOTS_PER_HELLO = 1000;
export const MAX_YAW_RAD = 3.14159266;

export const MISSION_OUTCOMES = ['COMPLETED', 'FAILED', 'CANCELLED'] as const;
export const MISSION_FAILURE_REASONS = ['emergency_stop', 'low_battery'] as const;
export const COMMAND_REJECTION_REASONS = [
  'outside_warehouse',
  'emergency_stop_active',
  'low_battery',
  'charging_or_returning',
  'another_mission_active',
  'unknown_mission',
  'expired',
  'invalid_command',
  'unknown_robot',
  'manual_control_active',
  'unknown_session',
] as const;
export const DRIVING_STATES = ['DRIVING', 'HALTED', 'ENDED'] as const;
export const DRIVING_END_REASONS = ['released', 'emergency_stop', 'no_orders', 'replaced'] as const;

export type MissionOutcome = (typeof MISSION_OUTCOMES)[number];
export type MissionFailureReason = (typeof MISSION_FAILURE_REASONS)[number];
export type CommandRejectionReason = (typeof COMMAND_REJECTION_REASONS)[number];
export type DrivingState = (typeof DRIVING_STATES)[number];
export type DrivingEndReason = (typeof DRIVING_END_REASONS)[number];

export interface EndedMission {
  missionId: string;
  outcome: MissionOutcome;
  reason: MissionFailureReason | null;
}

/** What `hello` says about one robot. */
export interface RobotReport {
  robotId: string;
  emergencyStopped: boolean;
  activeMissionId: string | null;
  lastMission: EndedMission | null;
}

/** The robot's answer to one command. */
export interface CommandAnswer {
  commandId: string;
  robotId: string;
  result: 'ACCEPTED' | 'REJECTED';
  reason: CommandRejectionReason | null;
}

export type MissionFinished = EndedMission & { robotId: string };

/** Where a robot is while someone drives it (ADR-0027). */
export interface DrivingReport {
  robotId: string;
  sessionId: string;
  /** HALTED: no valid order for 300 ms, the robot stopped by itself and the session goes on. */
  state: DrivingState;
  endReason: DrivingEndReason | null;
  /** The last order the robot accepted, 0 before the first one. */
  lastSequence: number;
  /** In the map frame. */
  pose: { xM: number; yM: number; yawRad: number };
  /** In the robot's own frame. */
  velocity: { linearMps: number; angularRadps: number };
}

export type RobotMessage =
  | { event: 'hello'; robots: RobotReport[] }
  | { event: 'command_result'; answer: CommandAnswer }
  | { event: 'mission_finished'; mission: MissionFinished }
  | { event: 'driving_state'; report: DrivingReport };

/** The message breaks its contract. Names the field, never the received value (untrusted data). */
export class InvalidRobotMessageError extends Error {
  constructor(problem: string) {
    super(problem);
    this.name = 'InvalidRobotMessageError';
  }
}

/** Reads one message, or throws InvalidRobotMessageError. Unknown fields are ignored. */
export function parseRobotMessage(text: string): RobotMessage {
  const message = readObject(parseJson(text), 'message');
  const data = readObject(message.data, 'data');
  switch (message.event) {
    case 'hello':
      return { event: 'hello', robots: readRobots(data.robots) };
    case 'command_result':
      return { event: 'command_result', answer: readAnswer(data) };
    case 'mission_finished':
      return {
        event: 'mission_finished',
        mission: { ...readEndedMission(data, ''), robotId: readRobotId(data.robot_id, 'robot_id') },
      };
    case 'driving_state':
      return { event: 'driving_state', report: readDrivingReport(data) };
    default:
      throw invalid('event');
  }
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    // The parser's own message quotes the text: do not keep it.
    throw new InvalidRobotMessageError('message is not JSON');
  }
}

function readRobots(value: unknown): RobotReport[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > MAX_ROBOTS_PER_HELLO) {
    throw invalid('robots');
  }
  return value.map((item: unknown, index) => readRobot(item, `robots[${String(index)}]`));
}

function readRobot(value: unknown, field: string): RobotReport {
  const robot = readObject(value, field);
  if (typeof robot.emergency_stopped !== 'boolean') {
    throw invalid(`${field}.emergency_stopped`);
  }
  const lastMission = `${field}.last_mission`;
  return {
    robotId: readRobotId(robot.robot_id, `${field}.robot_id`),
    emergencyStopped: robot.emergency_stopped,
    activeMissionId:
      robot.active_mission_id === null
        ? null
        : readUuid(robot.active_mission_id, `${field}.active_mission_id`),
    lastMission:
      robot.last_mission === null
        ? null
        : readEndedMission(readObject(robot.last_mission, lastMission), `${lastMission}.`),
  };
}

function readAnswer(data: Record<string, unknown>): CommandAnswer {
  return {
    commandId: readUuid(data.command_id, 'command_id'),
    robotId: readRobotId(data.robot_id, 'robot_id'),
    result: readChoice(data.result, 'result', ['ACCEPTED', 'REJECTED']),
    reason:
      data.reason === null ? null : readChoice(data.reason, 'reason', COMMAND_REJECTION_REASONS),
  };
}

function readEndedMission(data: Record<string, unknown>, prefix: string): EndedMission {
  return {
    missionId: readUuid(data.mission_id, `${prefix}mission_id`),
    outcome: readChoice(data.outcome, `${prefix}outcome`, MISSION_OUTCOMES),
    reason:
      data.reason === null
        ? null
        : readChoice(data.reason, `${prefix}reason`, MISSION_FAILURE_REASONS),
  };
}

function readDrivingReport(data: Record<string, unknown>): DrivingReport {
  const pose = readObject(data.pose, 'pose');
  readChoice(pose.frame_id, 'pose.frame_id', ['map']);
  const yawRad = readNumber(pose.yaw_rad, 'pose.yaw_rad');
  if (Math.abs(yawRad) > MAX_YAW_RAD) {
    throw invalid('pose.yaw_rad');
  }
  const velocity = readObject(data.velocity, 'velocity');
  const lastSequence = readNumber(data.last_sequence, 'last_sequence');
  if (!Number.isInteger(lastSequence) || lastSequence < 0) {
    throw invalid('last_sequence');
  }
  return {
    robotId: readRobotId(data.robot_id, 'robot_id'),
    sessionId: readUuid(data.session_id, 'session_id'),
    state: readChoice(data.state, 'state', DRIVING_STATES),
    endReason:
      data.end_reason === null
        ? null
        : readChoice(data.end_reason, 'end_reason', DRIVING_END_REASONS),
    lastSequence,
    pose: {
      xM: readNumber(pose.x_m, 'pose.x_m'),
      yM: readNumber(pose.y_m, 'pose.y_m'),
      yawRad,
    },
    velocity: {
      linearMps: readNumber(velocity.linear_x_mps, 'velocity.linear_x_mps'),
      angularRadps: readNumber(velocity.angular_z_radps, 'velocity.angular_z_radps'),
    },
  };
}

function readObject(value: unknown, field: string): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw invalid(field);
  }
  return value as Record<string, unknown>;
}

function readRobotId(value: unknown, field: string): string {
  return readText(value, field, ROBOT_ID_PATTERN);
}

function readUuid(value: unknown, field: string): string {
  return readText(value, field, UUID_PATTERN);
}

function readNumber(value: unknown, field: string): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw invalid(field);
  }
  return value;
}

function readText(value: unknown, field: string, pattern: RegExp): string {
  if (typeof value !== 'string' || !pattern.test(value)) {
    throw invalid(field);
  }
  return value;
}

function readChoice<T extends string>(value: unknown, field: string, choices: readonly T[]): T {
  const choice = choices.find((candidate) => candidate === value);
  if (choice === undefined) {
    throw invalid(field);
  }
  return choice;
}

function invalid(field: string): InvalidRobotMessageError {
  return new InvalidRobotMessageError(`${field} is invalid`);
}
