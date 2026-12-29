/**
 * A mission sends one robot to one point (ADR-0026). Its states are a subset of
 * docs/architecture/domain-model.md section 5: no CREATED (a mission is born with its robot) and no
 * INTERRUPTED (nothing is reassigned).
 */
export const MISSION_STATES = [
  /** Stored, and not yet confirmed by the robot. */
  'ASSIGNED',
  'IN_PROGRESS',
  'COMPLETED',
  'FAILED',
  'CANCELLED',
] as const;
export type MissionState = (typeof MISSION_STATES)[number];

/** From ASSIGNED every end is possible too: the robot's start confirmation can be lost. */
const NEXT_STATES: Record<MissionState, readonly MissionState[]> = {
  ASSIGNED: ['IN_PROGRESS', 'COMPLETED', 'FAILED', 'CANCELLED'],
  IN_PROGRESS: ['COMPLETED', 'FAILED', 'CANCELLED'],
  COMPLETED: [],
  FAILED: [],
  CANCELLED: [],
};

export function statesLeadingTo(state: MissionState): MissionState[] {
  return MISSION_STATES.filter((from) => NEXT_STATES[from].includes(state));
}

export function isFinal(state: MissionState): boolean {
  return NEXT_STATES[state].length === 0;
}

/** `failure_reason` in openapi.yaml. */
export type FailureReason =
  // The robot refused the start (`reason` of command.result.v1).
  | 'outside_warehouse'
  | 'emergency_stop_active'
  | 'low_battery'
  | 'charging_or_returning'
  | 'another_mission_active'
  | 'expired'
  | 'invalid_command'
  | 'unknown_robot'
  | 'manual_control_active'
  // The robot gave the mission up (it also uses low_battery).
  | 'emergency_stop'
  // The backend's own.
  | 'not_connected'
  | 'lost_by_robot';

/** Destination in the map frame (REP-103), metres. */
export interface MissionTarget {
  xM: number;
  yM: number;
}

export interface Mission {
  missionId: string;
  robotId: string;
  target: MissionTarget;
  state: MissionState;
  /** Only when FAILED, and null even then if the robot gave no reason. */
  failureReason: FailureReason | null;
  requestedBy: string;
  createdAt: Date;
  /** When the backend learned that the robot had started. Null if it only learned the end. */
  startedAt: Date | null;
  endedAt: Date | null;
}

/** How a mission ended, as the robot tells it. */
export interface MissionEnd {
  missionId: string;
  outcome: 'COMPLETED' | 'FAILED' | 'CANCELLED';
  reason: 'emergency_stop' | 'low_battery' | null;
}

/** What a robot says about its missions when it (re)connects. */
export interface RobotMissionReport {
  robotId: string;
  activeMissionId: string | null;
  lastMission: MissionEnd | null;
}
