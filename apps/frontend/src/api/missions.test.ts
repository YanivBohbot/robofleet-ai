import { describe, expect, it } from 'vitest';

import { missionFixture } from '../test/fixtures';
import { isActiveMission, cancelMissionPath, parseMission, parseMissionList } from './missions';
import { ContractError } from './types';

describe('mission parser', () => {
  it('reads a mission as the backend sends it', () => {
    expect(parseMission(missionFixture())).toEqual(missionFixture());
    expect(parseMissionList({ items: [missionFixture()] })).toEqual([missionFixture()]);
  });

  it.each([
    ['no robot', { robot_id: undefined }],
    ['an unknown state', { state: 'PAUSED' }],
    ['a target without y', { target: { x_m: 3 } }],
    ['a target that is not a number', { target: { x_m: '3', y_m: 4 } }],
  ])('refuses %s', (_name, change) => {
    expect(() => parseMission({ ...missionFixture(), ...change })).toThrow(ContractError);
  });

  it('keeps a failure reason it does not know, so that one new reason cannot hide the list', () => {
    const mission = parseMission({
      ...missionFixture(),
      state: 'FAILED',
      failure_reason: 'wheel_blocked',
    });
    expect(mission.failure_reason).toBe('wheel_blocked');
  });
});

describe('mission helpers', () => {
  it('counts a mission as active until it ends', () => {
    expect(isActiveMission(missionFixture({ state: 'ASSIGNED' }))).toBe(true);
    expect(isActiveMission(missionFixture({ state: 'IN_PROGRESS' }))).toBe(true);
    for (const state of ['COMPLETED', 'FAILED', 'CANCELLED'] as const) {
      expect(isActiveMission(missionFixture({ state }))).toBe(false);
    }
  });

  it('puts only a UUID in the cancel path', () => {
    expect(cancelMissionPath(missionFixture().mission_id)).toBe(
      '/api/v1/missions/0b6f1c1e-7a52-4c1e-9d0a-000000000001/cancel',
    );
    expect(() => cancelMissionPath('../robots')).toThrow(ContractError);
  });
});
