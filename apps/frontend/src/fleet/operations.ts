import type { OperationalStatus, RobotLiveState } from '../api/types';

/** Operations order: on a mission, then moving, then the rest (charging, idle, faults, unknown). */
const STATUS_RANK: Record<OperationalStatus, number> = {
  EXECUTING_MISSION: 0,
  MOVING: 1,
  CHARGING: 2,
  IDLE: 3,
  MAINTENANCE: 4,
  ERROR: 5,
  EMERGENCY_STOPPED: 6,
};
const UNKNOWN_RANK = 7;

export function isInMotion(robot: RobotLiveState): boolean {
  return robot.operational_status === 'MOVING' || robot.operational_status === 'EXECUTING_MISSION';
}

/** Robots in the operations order, by robot id within a status. */
export function operationsOrder(items: readonly RobotLiveState[]): RobotLiveState[] {
  const rank = (robot: RobotLiveState) =>
    robot.operational_status === null ? UNKNOWN_RANK : STATUS_RANK[robot.operational_status];
  return [...items].sort((a, b) => rank(a) - rank(b) || a.robot_id.localeCompare(b.robot_id));
}
