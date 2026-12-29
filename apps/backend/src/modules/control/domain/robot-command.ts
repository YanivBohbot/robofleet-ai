/**
 * What the backend sends on the robot channel: commands (ADR-0026), and the motion orders of manual
 * driving (ADR-0027). Contracts: command.v1 and drive.v1 in
 * packages/event-contracts/schemas/robot-channel/ (checked by robot-message.contract.spec.ts).
 */
export const COMMAND_TYPES = [
  'START_MISSION',
  'CANCEL_MISSION',
  'EMERGENCY_STOP',
  'RESET_EMERGENCY_STOP',
  // Manual driving (ADR-0027).
  'START_MANUAL',
  'END_MANUAL',
] as const;

/** Destination in the map frame (REP-103), metres. */
export interface MissionTarget {
  xM: number;
  yM: number;
}

export type RobotCommand =
  | { type: 'START_MISSION'; missionId: string; target: MissionTarget }
  | { type: 'CANCEL_MISSION'; missionId: string }
  | { type: 'EMERGENCY_STOP' }
  | { type: 'RESET_EMERGENCY_STOP' }
  | { type: 'START_MANUAL'; sessionId: string }
  | { type: 'END_MANUAL'; sessionId: string };

/** The robot ignores a faster order (ADR-0027). */
export const MAX_LINEAR_MPS = 1.0;
export const MAX_ANGULAR_RADPS = 1.5;

/** One motion order of a driving session, in the robot's own frame (REP-103). */
export interface DriveOrder {
  sequence: number;
  linearMps: number;
  angularRadps: number;
}

/** The mission a command is about, or null. */
export function missionIdOf(command: RobotCommand): string | null {
  return 'missionId' in command ? command.missionId : null;
}

/** The driving session a command is about, or null. */
export function sessionIdOf(command: RobotCommand): string | null {
  return 'sessionId' in command ? command.sessionId : null;
}

/** The WebSocket text of one command, `{ event: "command", data }`. */
export function toCommandMessage(input: {
  commandId: string;
  robotId: string;
  command: RobotCommand;
  expiresAt: Date;
}): string {
  const { commandId, robotId, command, expiresAt } = input;
  const target = command.type === 'START_MISSION' ? command.target : null;
  const sessionId = sessionIdOf(command);
  return JSON.stringify({
    event: 'command',
    data: {
      command_id: commandId,
      robot_id: robotId,
      type: command.type,
      expires_at: expiresAt.toISOString(),
      mission_id: missionIdOf(command),
      target: target === null ? null : { x_m: target.xM, y_m: target.yM },
      ...(sessionId === null ? {} : { session_id: sessionId }),
    },
  });
}

/**
 * The WebSocket text of one motion order, `{ event: "drive", data }`. An invalid one makes the
 * simulator close the channel of all its robots: the order must be checked before.
 */
export function toDriveMessage(input: {
  robotId: string;
  sessionId: string;
  order: DriveOrder;
  expiresAt: Date;
}): string {
  const { robotId, sessionId, order, expiresAt } = input;
  return JSON.stringify({
    event: 'drive',
    data: {
      robot_id: robotId,
      session_id: sessionId,
      sequence: order.sequence,
      expires_at: expiresAt.toISOString(),
      linear_mps: order.linearMps,
      angular_radps: order.angularRadps,
    },
  });
}
