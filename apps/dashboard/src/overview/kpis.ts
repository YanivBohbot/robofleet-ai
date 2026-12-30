import type { RobotLiveState } from '../api/types';
import { isPossiblyStale, lagSeconds } from '../fleet/freshness';

/**
 * Fleet summary for the KPI strip, computed from the polled snapshot only (no extra request).
 * The groups follow the floor-view legend: "moving" is MOVING or EXECUTING_MISSION, "in error" is
 * ERROR or EMERGENCY_STOPPED.
 */
export interface FleetKpis {
  total: number;
  online: number;
  moving: number;
  charging: number;
  inError: number;
  /** Mean of the known battery values, or null when no robot reports one. */
  averageBattery: number | null;
  /** How many robots the average covers. */
  batteryReported: number;
  /** Lowest known battery; ties go to the smallest robot id. */
  lowestBattery: { robotId: string; percent: number } | null;
  /** More than 5 s behind the newest robot on the sim clock. */
  possiblyStale: number;
  /** Never reported a `last_seen_at`: no data, which is not the same as stale. */
  noData: number;
}

export function computeFleetKpis(
  items: readonly RobotLiveState[],
  newestMs: number | null,
): FleetKpis {
  let online = 0;
  let moving = 0;
  let charging = 0;
  let inError = 0;
  let batterySum = 0;
  let batteryReported = 0;
  let lowest: FleetKpis['lowestBattery'] = null;
  let possiblyStale = 0;
  let noData = 0;

  for (const robot of items) {
    if (robot.connectivity === 'ONLINE') online += 1;
    switch (robot.operational_status) {
      case 'MOVING':
      case 'EXECUTING_MISSION':
        moving += 1;
        break;
      case 'CHARGING':
        charging += 1;
        break;
      case 'ERROR':
      case 'EMERGENCY_STOPPED':
        inError += 1;
        break;
      default:
        break;
    }
    const battery = robot.battery_percentage;
    if (battery !== null) {
      batterySum += battery;
      batteryReported += 1;
      if (
        lowest === null ||
        battery < lowest.percent ||
        (battery === lowest.percent && robot.robot_id < lowest.robotId)
      ) {
        lowest = { robotId: robot.robot_id, percent: battery };
      }
    }
    if (robot.last_seen_at === null) {
      noData += 1;
    } else if (isPossiblyStale(lagSeconds(robot, newestMs))) {
      possiblyStale += 1;
    }
  }

  return {
    total: items.length,
    online,
    moving,
    charging,
    inError,
    averageBattery: batteryReported === 0 ? null : batterySum / batteryReported,
    batteryReported,
    lowestBattery: lowest,
    possiblyStale,
    noData,
  };
}
