import type { RobotLiveState } from '../api/types';
import { computeWatchlist } from '../fleet/health';

/**
 * Client-side filters of the overview's fleet table. "Attention" is exactly the maintenance
 * watchlist (src/fleet/health.ts), so the two views never disagree about who needs a look.
 */
export type FleetFilter = 'all' | 'moving' | 'charging' | 'attention';

export const FLEET_FILTERS: readonly { id: FleetFilter; label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'moving', label: 'Moving' },
  { id: 'charging', label: 'Charging' },
  { id: 'attention', label: 'Attention' },
];

function isMoving(robot: RobotLiveState): boolean {
  return robot.operational_status === 'MOVING' || robot.operational_status === 'EXECUTING_MISSION';
}

/** Same grouping as the KPI "Charging": the operational status, not the `charging` flag. */
function isCharging(robot: RobotLiveState): boolean {
  return robot.operational_status === 'CHARGING';
}

export function filterFleet(
  items: readonly RobotLiveState[],
  filter: FleetFilter,
  newestMs: number | null,
): readonly RobotLiveState[] {
  switch (filter) {
    case 'all':
      return items;
    case 'moving':
      return items.filter(isMoving);
    case 'charging':
      return items.filter(isCharging);
    case 'attention': {
      const flagged = new Set(computeWatchlist(items, newestMs).map((entry) => entry.robot_id));
      return items.filter((robot) => flagged.has(robot.robot_id));
    }
  }
}

/** How many robots each filter keeps, for the counts on the pills. */
export function filterCounts(
  items: readonly RobotLiveState[],
  newestMs: number | null,
): Record<FleetFilter, number> {
  return {
    all: items.length,
    moving: items.filter(isMoving).length,
    charging: items.filter(isCharging).length,
    attention: computeWatchlist(items, newestMs).length,
  };
}
