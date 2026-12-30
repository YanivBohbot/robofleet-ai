import { describe, expect, it } from 'vitest';

import { snapshotFixture, snapshotWithConnectivity } from '../test/fixtures';
import {
  formatPercent,
  formatSimTime,
  formatTemperature,
  formatWallTime,
  formatYaw,
  robotName,
  shortMissionId,
  shortRobotId,
  statusLabel,
} from './format';
import {
  POSSIBLY_STALE_AFTER_S,
  formatLag,
  isPossiblyStale,
  lagSeconds,
  newestSeenAtMs,
  noRobotIsSending,
} from './freshness';

describe('relative age on the simulated clock', () => {
  const { items } = snapshotFixture();
  const newest = newestSeenAtMs(items);

  it('takes the newest last_seen_at of the snapshot, ignoring robots never seen', () => {
    expect(newest).toBe(Date.parse('2026-01-01T08:02:10.000Z'));
  });

  it('measures each robot against the newest one, not against the wall clock', () => {
    const lags = items.map((robot) => lagSeconds(robot, newest));
    expect(lags).toEqual([0, 2.5, 8, 0, null]);
  });

  it('is null for an empty snapshot', () => {
    expect(newestSeenAtMs([])).toBeNull();
  });

  it('flags a robot as possibly stale only beyond 5 s', () => {
    expect(POSSIBLY_STALE_AFTER_S).toBe(5);
    expect(isPossiblyStale(5)).toBe(false);
    expect(isPossiblyStale(5.1)).toBe(true);
    expect(isPossiblyStale(null)).toBe(false);
  });

  it('formats the lag', () => {
    expect(formatLag(0)).toBe('newest');
    expect(formatLag(2.5)).toBe('2.5 s behind');
    expect(formatLag(72)).toBe('1 min 12 s behind');
    expect(formatLag(null)).toBe('no data');
  });
});

describe('no robot is sending', () => {
  it('is true when robots have reported and none is online', () => {
    expect(noRobotIsSending(snapshotWithConnectivity('STALE').items)).toBe(true);
    expect(noRobotIsSending(snapshotWithConnectivity('OFFLINE').items)).toBe(true);
  });

  it('is false as soon as one robot is online', () => {
    const [first, ...others] = snapshotWithConnectivity('STALE').items;
    if (first === undefined) {
      throw new Error('the fixture has no robot');
    }
    expect(noRobotIsSending([{ ...first, connectivity: 'ONLINE' }, ...others])).toBe(false);
  });

  it('is false when no robot has ever reported', () => {
    const neverSeen = snapshotFixture().items.filter((robot) => robot.last_seen_at === null);
    expect(neverSeen).toHaveLength(1);
    expect(noRobotIsSending(neverSeen)).toBe(false);
    expect(noRobotIsSending([])).toBe(false);
  });
});

describe('display formatting', () => {
  it('formats the simulated time of day in UTC, without the scenario date', () => {
    expect(formatSimTime('2026-01-01T08:02:07.500Z')).toBe('08:02:07.5');
    expect(formatSimTime(null)).toBe('—');
    expect(formatSimTime('not a date')).toBe('—');
  });

  it('formats SI values with their units', () => {
    expect(formatPercent(87.4)).toBe('87 %');
    expect(formatPercent(87.44, 1)).toBe('87.4 %');
    expect(formatPercent(null)).toBe('—');
    expect(formatTemperature(31.26)).toBe('31.3 °C');
    expect(formatTemperature(null)).toBe('—');
    expect(formatYaw(Math.PI / 2)).toBe('1.571 rad (90°)');
  });

  it('shortens robot ids for the map labels', () => {
    expect(shortRobotId('rbt-sim-amr-0003')).toBe('R3');
    expect(shortRobotId('rbt-sim-amr-0120')).toBe('R120');
    expect(shortRobotId('rbt-alpha')).toBe('lpha');
  });

  it('names a robot in a sentence, with its full id when it has no number', () => {
    expect(robotName('rbt-sim-amr-0001')).toBe('Robot 1');
    expect(robotName('rbt-alpha')).toBe('rbt-alpha');
  });

  it('keeps the first block of a mission id, enough to recognise it in a table', () => {
    expect(shortMissionId('0b6f1c1e-7a52-4c1e-9d0a-000000000001')).toBe('0b6f1c1e');
  });

  it('shows a backend time in local time, with the day when it is not today', () => {
    const now = new Date(2026, 11, 28, 15, 0);
    expect(formatWallTime(new Date(2026, 11, 28, 9, 41).toISOString(), now)).toBe('09:41');
    expect(formatWallTime(new Date(2026, 11, 27, 9, 41).toISOString(), now)).toBe('27 Dec, 09:41');
    expect(formatWallTime('not a date', now)).toBe('—');
  });

  it('labels statuses in plain words', () => {
    expect(statusLabel('EXECUTING_MISSION')).toBe('On mission');
    expect(statusLabel('EMERGENCY_STOPPED')).toBe('E-stopped');
    expect(statusLabel(null)).toBe('Unknown');
  });
});
