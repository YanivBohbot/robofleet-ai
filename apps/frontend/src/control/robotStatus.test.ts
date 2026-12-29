import { describe, expect, it } from 'vitest';

import { drivingState } from '../test/driving';
import { robotStatus } from './robotStatus';

const MOVING = { linear_x_mps: 0.6, angular_z_radps: 0 };

describe('the status of the driven robot (rule 10)', () => {
  it('says "standing still" only once the robot accepted an order after the last motion', () => {
    expect(robotStatus(drivingState({ last_sequence: 0 }), 0, true)).toBe('still');
    // Speed 0, but reported before the robot executed order 7, which moves it.
    expect(robotStatus(drivingState({ last_sequence: 6 }), 7, true)).toBe('driving');
    expect(robotStatus(drivingState({ last_sequence: 7 }), 7, true)).toBe('driving');
    expect(robotStatus(drivingState({ last_sequence: 8 }), 7, true)).toBe('still');
    expect(robotStatus(drivingState({ last_sequence: 8, velocity: MOVING }), 7, true)).toBe(
      'driving',
    );
  });

  it('claims nothing without a recent report', () => {
    const nothing = { state: null, last_sequence: null, pose: null, velocity: null };
    expect(robotStatus(nothing, 0, true)).toBe('waiting');
    expect(robotStatus(nothing, 0, false)).toBe('no_report');
    expect(robotStatus(drivingState({ last_sequence: 8 }), 0, false)).toBe('no_report');
  });

  it('says that the robot stopped by itself when the robot says so', () => {
    expect(robotStatus(drivingState({ state: 'HALTED' }), 3, false)).toBe('halted');
  });
});
