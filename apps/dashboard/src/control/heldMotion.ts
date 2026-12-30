/** The keys and buttons held right now, as a motion of the robot. */
import type { Motion } from '../api/manualControl';

/** The only speeds of the dashboard, under the robot's limits of 1.0 m/s and 1.5 rad/s. */
export const DRIVE_SPEED_MPS = 0.6;
export const TURN_SPEED_RADPS = 1.0;

export type Direction = 'forward' | 'back' | 'left' | 'right';

export const STANDING_STILL: Motion = { linear_mps: 0, angular_radps: 0 };

export function isStandingStill({ linear_mps, angular_radps }: Motion): boolean {
  return linear_mps === 0 && angular_radps === 0;
}

/** Opposite directions cancel out. Left is positive (REP-103), also in reverse. */
export function motionOf(held: ReadonlySet<Direction>): Motion {
  const forward = Number(held.has('forward')) - Number(held.has('back'));
  const left = Number(held.has('left')) - Number(held.has('right'));
  return { linear_mps: forward * DRIVE_SPEED_MPS, angular_radps: left * TURN_SPEED_RADPS };
}

const ARROW_KEYS: ReadonlyMap<string, Direction> = new Map([
  ['ArrowUp', 'forward'],
  ['ArrowDown', 'back'],
  ['ArrowLeft', 'left'],
  ['ArrowRight', 'right'],
]);

/**
 * `code` is the `KeyboardEvent.code` of the arrow. `key` can change between the press and the
 * release (Shift and the number pad), and the robot would go on.
 */
export function directionOfArrow(code: string): Direction | undefined {
  return ARROW_KEYS.get(code);
}
