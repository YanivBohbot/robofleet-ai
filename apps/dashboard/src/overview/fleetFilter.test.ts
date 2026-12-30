import { describe, expect, it } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { filterCounts, filterFleet } from './fleetFilter';
import { newestSeenAtMs } from '../fleet/freshness';

describe('filterFleet', () => {
  const { items } = snapshotFixture();
  const newest = newestSeenAtMs(items);
  const ids = (filter: Parameters<typeof filterFleet>[1]) =>
    filterFleet(items, filter, newest).map((robot) => robot.robot_id);

  it('keeps everything for All, as the same array', () => {
    expect(filterFleet(items, 'all', newest)).toBe(items);
  });

  it('Moving is MOVING or EXECUTING_MISSION', () => {
    expect(ids('moving')).toEqual(['rbt-sim-amr-0001', 'rbt-sim-amr-0004']);
  });

  it('Charging follows the operational status', () => {
    expect(ids('charging')).toEqual(['rbt-sim-amr-0002']);
  });

  it('Attention is the maintenance watchlist, in table order', () => {
    expect(ids('attention')).toEqual(['rbt-sim-amr-0002', 'rbt-sim-amr-0003', 'rbt-sim-amr-0005']);
  });

  it('counts each filter', () => {
    expect(filterCounts(items, newest)).toEqual({ all: 5, moving: 2, charging: 1, attention: 3 });
    expect(filterCounts([], null)).toEqual({ all: 0, moving: 0, charging: 0, attention: 0 });
  });
});
