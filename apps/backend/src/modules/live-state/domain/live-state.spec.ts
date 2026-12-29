import type { LiveHashV1 } from './live-hash';
import { toRobotLiveState, unknownLiveState } from './live-state';

const ROBOT = 'rbt-sim-amr-0001';

const REQUIRED: LiveHashV1 = {
  last_seen_at: '2026-12-06T11:30:01Z',
  last_sequence: '1843',
  updated_at: '2026-12-06T11:30:01.009Z',
};
const NOW = new Date('2026-12-06T11:30:01.500Z');

describe('toRobotLiveState (live.v1 hash -> RobotLiveState)', () => {
  it('maps every field: decimal strings to numbers, "true"/"false" to booleans, a full pose', () => {
    const state = toRobotLiveState(
      ROBOT,
      {
        ...REQUIRED,
        connectivity: 'ONLINE',
        operational_status: 'EXECUTING_MISSION',
        x_m: '12.4',
        y_m: '3.75',
        yaw_rad: '1.5708',
        battery_percentage: '76.5',
        charging: 'true',
        temperature_c: '41.2',
        mission_id: '0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d',
        mission_progress_percent: '42',
      },
      NOW,
    );

    expect(state).toEqual({
      robotId: ROBOT,
      connectivity: 'ONLINE',
      operationalStatus: 'EXECUTING_MISSION',
      pose: { frameId: 'map', xM: 12.4, yM: 3.75, yawRad: 1.5708 },
      batteryPercentage: 76.5,
      charging: true,
      temperatureC: 41.2,
      missionId: '0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d',
      missionProgressPercent: 42,
      lastSeenAt: '2026-12-06T11:30:01Z',
    });
  });

  it('maps "false" to false (not to null)', () => {
    expect(toRobotLiveState(ROBOT, { ...REQUIRED, charging: 'false' }, NOW).charging).toBe(false);
  });

  it('maps absent fields to null and an absent connectivity to UNKNOWN', () => {
    expect(toRobotLiveState(ROBOT, REQUIRED, NOW)).toEqual({
      robotId: ROBOT,
      connectivity: 'UNKNOWN',
      operationalStatus: null,
      pose: null,
      batteryPercentage: null,
      charging: null,
      temperatureC: null,
      missionId: null,
      missionProgressPercent: null,
      lastSeenAt: '2026-12-06T11:30:01Z',
    });
  });

  it.each([
    ['x_m only', { x_m: '1' }],
    ['x_m and y_m', { x_m: '1', y_m: '2' }],
    ['y_m and yaw_rad', { y_m: '2', yaw_rad: '0.1' }],
  ])('returns no pose when only %s is known', (_case, partial) => {
    expect(toRobotLiveState(ROBOT, { ...REQUIRED, ...partial }, NOW).pose).toBeNull();
  });

  it.each([
    ['-1.2e-05', -0.000012],
    ['-3.5', -3.5],
    ['1E+3', 1000],
    ['0', 0],
  ])('parses the decimal string %j as %d', (text, value) => {
    const state = toRobotLiveState(ROBOT, { ...REQUIRED, x_m: text, y_m: '0', yaw_rad: text }, NOW);

    expect(state.pose).toEqual({ frameId: 'map', xM: value, yM: 0, yawRad: value });
  });

  it('maps a missing hash to an UNKNOWN state with every other field null', () => {
    expect(toRobotLiveState(ROBOT, null, NOW)).toEqual(unknownLiveState(ROBOT));
    expect(unknownLiveState(ROBOT)).toEqual({
      robotId: ROBOT,
      connectivity: 'UNKNOWN',
      operationalStatus: null,
      pose: null,
      batteryPercentage: null,
      charging: null,
      temperatureC: null,
      missionId: null,
      missionProgressPercent: null,
      lastSeenAt: null,
    });
  });
});

describe('toRobotLiveState when nobody updates the live state any more', () => {
  const connectivityAfter = (stored: Partial<LiveHashV1>, elapsedMs: number) =>
    toRobotLiveState(
      ROBOT,
      { ...REQUIRED, ...stored },
      new Date(Date.parse(REQUIRED.updated_at) + elapsedMs),
    ).connectivity;

  it.each([
    ['just under the limit', 9_999, 'ONLINE'],
    ['exactly at the limit', 10_000, 'ONLINE'],
    ['just over the limit', 10_001, 'STALE'],
    ['a day old', 86_400_000, 'STALE'],
    ['in the future (clock skew)', -60_000, 'ONLINE'],
  ])('a stored ONLINE whose last write is %s (%d ms) is %s', (_case, elapsedMs, expected) => {
    expect(connectivityAfter({ connectivity: 'ONLINE' }, elapsedMs)).toBe(expected);
  });

  it.each(['STALE', 'OFFLINE', 'UNKNOWN'] as const)('returns a stored %s as it is', (stored) => {
    expect(connectivityAfter({ connectivity: stored }, 86_400_000)).toBe(stored);
  });

  it('keeps an absent connectivity UNKNOWN', () => {
    expect(connectivityAfter({}, 86_400_000)).toBe('UNKNOWN');
  });
});
