/**
 * Commands of the robot channel (ADR-0026). Contract:
 * packages/event-contracts/schemas/robot-channel/command.v1.schema.json (checked by
 * robot-message.contract.spec.ts).
 */
export const COMMAND_TYPES = [
  'START_MISSION',
  'CANCEL_MISSION',
  'EMERGENCY_STOP',
  'RESET_EMERGENCY_STOP',
  // Manual driving (ADR-0027). The robot knows them; the backend does not send them yet.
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
  | { type: 'RESET_EMERGENCY_STOP' };

/** The mission a command is about, or null for a stop and its reset. */
export function missionIdOf(command: RobotCommand): string | null {
  return 'missionId' in command ? command.missionId : null;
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
  return JSON.stringify({
    event: 'command',
    data: {
      command_id: commandId,
      robot_id: robotId,
      type: command.type,
      expires_at: expiresAt.toISOString(),
      mission_id: missionIdOf(command),
      target: target === null ? null : { x_m: target.xM, y_m: target.yM },
    },
  });
}
