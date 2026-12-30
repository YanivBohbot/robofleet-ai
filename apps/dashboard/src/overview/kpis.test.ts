import { describe, expect, it } from 'vitest';

import type { RobotLiveState } from '../api/types';
import { snapshotFixture } from '../test/fixtures';
import { newestSeenAtMs } from '../fleet/freshness';
import { computeFleetKpis } from './kpis';

function robot(id: string, patch: Partial<RobotLiveState> = {}): RobotLiveState {
  return {
    robot_id: id,
    connectivity: 'ONLINE',
    operational_status: 'IDLE',
    pose: null,
    battery_percentage: 50,
    charging: false,
    temperature_c: null,
    mission_id: null,
    mission_progress_percent: null,
    last_seen_at: '2026-01-01T08:00:00.000Z',
    ...patch,
  };
}

describe('computeFleetKpis', () => {
  it('summarises the warehouse-1 fixture', () => {
    const { items } = snapshotFixture();
    const kpis = computeFleetKpis(items, newestSeenAtMs(items));
    expect(kpis).toEqual({
      total: 5,
      online: 4,
      // MOVING + EXECUTING_MISSION
      moving: 2,
      charging: 1,
      inError: 0,
      averageBattery: (87.4 * 3 + 12) / 4,
      batteryReported: 4,
      lowestBattery: { robotId: 'rbt-sim-amr-0002', percent: 12 },
      // Robot 3 is 8 s behind; robot 5 never reported, which is "no data", not stale.
      possiblyStale: 1,
      noData: 1,
    });
  });

  it('counts ERROR and EMERGENCY_STOPPED as in error', () => {
    const kpis = computeFleetKpis(
      [
        robot('a', { operational_status: 'ERROR' }),
        robot('b', { operational_status: 'EMERGENCY_STOPPED' }),
        robot('c', { operational_status: 'MAINTENANCE' }),
      ],
      null,
    );
    expect(kpis.inError).toBe(2);
    expect(kpis.moving).toBe(0);
  });

  it('breaks a battery tie with the smallest robot id', () => {
    const kpis = computeFleetKpis(
      [robot('rbt-3', { battery_percentage: 9 }), robot('rbt-1', { battery_percentage: 9 })],
      null,
    );
    expect(kpis.lowestBattery).toEqual({ robotId: 'rbt-1', percent: 9 });
  });

  it('has no average and no lowest robot when no battery is known', () => {
    const kpis = computeFleetKpis([robot('a', { battery_percentage: null })], null);
    expect(kpis.averageBattery).toBeNull();
    expect(kpis.batteryReported).toBe(0);
    expect(kpis.lowestBattery).toBeNull();
  });

  it('returns zeros for an empty snapshot', () => {
    const kpis = computeFleetKpis([], null);
    expect(kpis.total).toBe(0);
    expect(kpis.averageBattery).toBeNull();
    expect(kpis.possiblyStale).toBe(0);
    expect(kpis.noData).toBe(0);
  });
});
