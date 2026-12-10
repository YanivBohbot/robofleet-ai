import { describe, expect, it } from 'vitest';

import type { RobotLiveState } from '../api/types';
import { snapshotFixture } from '../test/fixtures';
import { newestSeenAtMs } from './freshness';
import {
  BATTERY_CRITICAL_PERCENT,
  BATTERY_LOW_PERCENT,
  TEMPERATURE_CRITICAL_C,
  TEMPERATURE_WARN_C,
  batteryBand,
  byBattery,
  computeWatchlist,
  healthReasons,
} from './health';

const NEWEST = Date.parse('2026-01-01T08:02:10.000Z');

function robot(overrides: Partial<RobotLiveState>): RobotLiveState {
  return {
    robot_id: 'rbt-x',
    connectivity: 'ONLINE',
    operational_status: 'IDLE',
    pose: { frame_id: 'map', x_m: 1, y_m: 1, yaw_rad: 0 },
    battery_percentage: 80,
    charging: false,
    temperature_c: 30,
    mission_id: null,
    mission_progress_percent: null,
    last_seen_at: '2026-01-01T08:02:10.000Z',
    ...overrides,
  };
}

function texts(r: RobotLiveState): string[] {
  return healthReasons(r, NEWEST).map((reason) => `${reason.severity}: ${reason.text}`);
}

describe('thresholds', () => {
  it('are the documented display thresholds', () => {
    expect([BATTERY_CRITICAL_PERCENT, BATTERY_LOW_PERCENT]).toEqual([15, 30]);
    expect([TEMPERATURE_WARN_C, TEMPERATURE_CRITICAL_C]).toEqual([45, 60]);
  });
});

describe('healthReasons', () => {
  it('reports nothing for a healthy robot', () => {
    expect(healthReasons(robot({}), NEWEST)).toEqual([]);
  });

  it('applies the battery thresholds at their edges', () => {
    expect(texts(robot({ battery_percentage: 30 }))).toEqual([]);
    expect(texts(robot({ battery_percentage: 29.9 }))).toEqual([
      'warning: Battery low at 29.9 % (under 30 %), not charging.',
    ]);
    expect(texts(robot({ battery_percentage: 15 }))).toEqual([
      'warning: Battery low at 15.0 % (under 30 %), not charging.',
    ]);
    expect(texts(robot({ battery_percentage: 14 }))).toEqual([
      'critical: Battery critical at 14.0 % (under 15 %), not charging.',
    ]);
  });

  it('counts a charging robot one level lower', () => {
    expect(texts(robot({ battery_percentage: 12, charging: true }))).toEqual([
      'warning: Battery critical at 12.0 % (under 15 %), charging.',
    ]);
    expect(texts(robot({ battery_percentage: 25, charging: true }))).toEqual([]);
  });

  it('applies the temperature thresholds (at or above)', () => {
    expect(texts(robot({ temperature_c: 44.9 }))).toEqual([]);
    expect(texts(robot({ temperature_c: 45 }))).toEqual([
      'warning: Temperature 45.0 °C (45 °C or more).',
    ]);
    expect(texts(robot({ temperature_c: 60 }))).toEqual([
      'critical: Temperature 60.0 °C (60 °C or more).',
    ]);
  });

  it('flags error, E-stop and maintenance statuses', () => {
    expect(texts(robot({ operational_status: 'ERROR' }))).toEqual(['critical: Status is Error.']);
    expect(texts(robot({ operational_status: 'EMERGENCY_STOPPED' }))).toEqual([
      'critical: Status is E-stopped.',
    ]);
    expect(texts(robot({ operational_status: 'MAINTENANCE' }))).toEqual([
      'warning: Status is Maintenance.',
    ]);
  });

  it('flags connectivity and a robot more than 5 s behind the newest one', () => {
    expect(texts(robot({ connectivity: 'OFFLINE' }))).toEqual(['critical: Offline.']);
    expect(texts(robot({ connectivity: 'STALE' }))).toEqual(['warning: Connectivity is stale.']);
    expect(texts(robot({ last_seen_at: '2026-01-01T08:02:05.000Z' }))).toEqual([]);
    expect(texts(robot({ last_seen_at: '2026-01-01T08:02:02.000Z' }))).toEqual([
      'warning: Possibly stale: 8.0 s behind the newest robot.',
    ]);
  });

  it('lists every reason, critical ones first', () => {
    expect(
      texts(robot({ operational_status: 'MAINTENANCE', battery_percentage: 5, temperature_c: 50 })),
    ).toEqual([
      'critical: Battery critical at 5.0 % (under 15 %), not charging.',
      'warning: Status is Maintenance.',
      'warning: Temperature 50.0 °C (45 °C or more).',
    ]);
  });
});

describe('computeWatchlist', () => {
  it('ranks the fixture: severity, then reason count, then robot id', () => {
    const { items } = snapshotFixture();
    const list = computeWatchlist(items, newestSeenAtMs(items));
    // 0002: critical battery while charging (warning). 0003: 8 s behind (warning).
    // 0005: never reported (warning). 0001 and 0004 are healthy.
    expect(list.map((entry) => [entry.robot_id, entry.severity])).toEqual([
      ['rbt-sim-amr-0002', 'warning'],
      ['rbt-sim-amr-0003', 'warning'],
      ['rbt-sim-amr-0005', 'warning'],
    ]);
    expect(list[2]?.reasons[0]?.text).toBe('No live data: the robot never reported.');
  });

  it('puts critical robots before warnings and more reasons before fewer', () => {
    const list = computeWatchlist(
      [
        robot({ robot_id: 'rbt-a', operational_status: 'MAINTENANCE' }),
        robot({ robot_id: 'rbt-b', operational_status: 'MAINTENANCE', temperature_c: 46 }),
        robot({ robot_id: 'rbt-c', operational_status: 'ERROR' }),
        robot({ robot_id: 'rbt-d' }),
      ],
      NEWEST,
    );
    expect(list.map((entry) => entry.robot_id)).toEqual(['rbt-c', 'rbt-b', 'rbt-a']);
  });

  it('is empty for an empty snapshot', () => {
    expect(computeWatchlist([], null)).toEqual([]);
  });
});

describe('battery overview helpers', () => {
  it('sorts by battery, lowest first, unknown last', () => {
    const { items } = snapshotFixture();
    expect(byBattery(items).map((r) => r.robot_id)).toEqual([
      'rbt-sim-amr-0002',
      'rbt-sim-amr-0001',
      'rbt-sim-amr-0003',
      'rbt-sim-amr-0004',
      'rbt-sim-amr-0005',
    ]);
  });

  it('puts a value in its band', () => {
    expect([batteryBand(null), batteryBand(14.9), batteryBand(15), batteryBand(30)]).toEqual([
      'unknown',
      'critical',
      'low',
      'ok',
    ]);
  });
});
