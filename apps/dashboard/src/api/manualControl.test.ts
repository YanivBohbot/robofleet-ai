import { describe, expect, it } from 'vitest';

import { SESSION_ID, drivingState } from '../test/driving';
import {
  checkReleased,
  drivingSessionPath,
  parseDrivingState,
  parseTakenSession,
  takeControlPath,
} from './manualControl';
import { ContractError } from './types';

const ROBOT = 'rbt-sim-amr-0001';
const taken = { session_id: SESSION_ID, robot_id: ROBOT };

describe('manual control paths', () => {
  it('only takes a robot id and a UUID', () => {
    expect(takeControlPath(ROBOT)).toBe(`/api/v1/robots/${ROBOT}/manual-control`);
    expect(drivingSessionPath(ROBOT, SESSION_ID, 'drive')).toBe(
      `/api/v1/robots/${ROBOT}/manual-control/${SESSION_ID}/drive`,
    );
    expect(() => drivingSessionPath(ROBOT, '../release', 'drive')).toThrow(ContractError);
    expect(() => drivingSessionPath('rbt-1/../x', SESSION_ID, 'drive')).toThrow(ContractError);
  });
});

describe('manual control answers', () => {
  it('gives control only with a 201 that names this robot', () => {
    expect(parseTakenSession({ status: 201, body: taken }, ROBOT)).toBe(SESSION_ID);
    for (const answer of [
      { status: 200, body: taken },
      { status: 201, body: null },
      { status: 201, body: { ...taken, robot_id: 'rbt-sim-amr-0002' } },
      { status: 201, body: { ...taken, session_id: 'x' } },
    ]) {
      expect(() => parseTakenSession(answer, ROBOT)).toThrow(ContractError);
    }
  });

  it('is released only with a 200 that names this session', () => {
    expect(() => {
      checkReleased({ status: 200, body: taken }, ROBOT, SESSION_ID);
    }).not.toThrow();
    for (const answer of [
      { status: 202, body: taken },
      { status: 200, body: null },
      { status: 200, body: { ...taken, robot_id: 'rbt-sim-amr-0002' } },
      { status: 200, body: { ...taken, session_id: ROBOT } },
    ]) {
      expect(() => {
        checkReleased(answer, ROBOT, SESSION_ID);
      }).toThrow(ContractError);
    }
  });

  it('reads the report of the robot, all null before the first one', () => {
    expect(parseDrivingState(drivingState())).toEqual(drivingState());
    const nothing = { state: null, last_sequence: null, pose: null, velocity: null };
    expect(parseDrivingState(nothing)).toEqual(nothing);
  });

  it.each([
    null,
    {},
    { ...drivingState(), state: 'ENDED' },
    { ...drivingState(), last_sequence: -1 },
    { ...drivingState(), last_sequence: '4' },
    { ...drivingState(), pose: { frame_id: 'map', x_m: '1', y_m: 0, yaw_rad: 0 } },
    { ...drivingState(), velocity: { linear_x_mps: Infinity, angular_z_radps: 0 } },
    { ...drivingState(), velocity: undefined },
  ])('refuses %j', (body) => {
    expect(() => parseDrivingState(body)).toThrow(ContractError);
  });
});
