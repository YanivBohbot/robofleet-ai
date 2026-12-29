import { act } from '@testing-library/react';
import { vi } from 'vitest';

import type { DriveOrder, DrivingState } from '../api/manualControl';

/** Helpers of the manual driving tests. Mocked API only. */

export const SESSION_ID = '7d0f6a52-3c1b-4f0e-8a55-000000000001';

/** A report of a robot that stands still. */
export function drivingState(changes: Partial<DrivingState> = {}): DrivingState {
  return {
    state: 'DRIVING',
    last_sequence: 1,
    pose: { frame_id: 'map', x_m: 12, y_m: 8, yaw_rad: 0 },
    velocity: { linear_x_mps: 0, angular_z_radps: 0 },
    ...changes,
  };
}

/** What a robot that accepted this order reports. */
export function reportOf({ sequence, linear_mps, angular_radps }: DriveOrder): DrivingState {
  return drivingState({
    last_sequence: sequence,
    velocity: { linear_x_mps: linear_mps, angular_z_radps: angular_radps },
  });
}

/** An answer that never comes: it fails like fetch when the page aborts it. */
export function hangUntilAborted<T>(signal: AbortSignal | null | undefined): Promise<T> {
  return new Promise((_resolve, reject) => {
    signal?.addEventListener('abort', () => {
      reject(signal.reason as Error);
    });
  });
}

/** Moves the fake clock, and lets the promises and React settle. */
export async function advance(ms: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });
}
