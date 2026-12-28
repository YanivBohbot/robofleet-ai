/** Below this, a mission is refused. The robot has its own, stricter or looser, limit. */
export const MINIMUM_BATTERY_PERCENTAGE = 25;

export interface RegisteredRobot {
  isActive: boolean;
  canNavigate: boolean;
}

/** The part of the live state that decides. null: unknown. */
export interface LiveRobot {
  connectivity: string;
  operationalStatus: string | null;
  charging: boolean | null;
  batteryPercentage: number | null;
}

/**
 * Why the robot cannot take a mission now, or null when it can. A first check, to answer the operator
 * clearly: the live state is a few seconds old at most, and the robot checks again (ADR-0026). The
 * limits of the warehouse are not here: only the robot knows them.
 */
export function whyNotReady(robot: RegisteredRobot, live: LiveRobot): string | null {
  if (!robot.isActive) {
    return 'it is not in service';
  }
  if (!robot.canNavigate) {
    return 'it cannot navigate';
  }
  if (live.connectivity !== 'ONLINE') {
    return 'it is not online';
  }
  if (live.operationalStatus === 'EMERGENCY_STOPPED') {
    return 'it is emergency stopped';
  }
  if (live.operationalStatus === 'CHARGING' || live.charging === true) {
    return 'it is charging';
  }
  if (live.batteryPercentage === null) {
    return 'its battery level is unknown';
  }
  if (live.batteryPercentage < MINIMUM_BATTERY_PERCENTAGE) {
    return `its battery is too low (minimum ${String(MINIMUM_BATTERY_PERCENTAGE)} %)`;
  }
  return null;
}
