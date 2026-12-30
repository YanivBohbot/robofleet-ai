import { describe, expect, it } from 'vitest';

import { directionOfArrow, motionOf, type Direction } from './heldMotion';

const motion = (...held: Direction[]) => motionOf(new Set(held));

describe('the held directions as speeds', () => {
  it.each<[Direction[], number, number]>([
    [[], 0, 0],
    [['forward'], 0.6, 0],
    [['back'], -0.6, 0],
    [['left'], 0, 1],
    [['right'], 0, -1],
    [['forward', 'left'], 0.6, 1],
    // Left stays positive in reverse (REP-103).
    [['back', 'left'], -0.6, 1],
    [['forward', 'back'], 0, 0],
    [['left', 'right'], 0, 0],
    [['forward', 'back', 'right'], 0, -1],
  ])('%j is %d m/s and %d rad/s', (held, linear, angular) => {
    expect(motion(...held)).toEqual({ linear_mps: linear, angular_radps: angular });
  });

  it('knows the four arrow keys only', () => {
    expect(['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight'].map(directionOfArrow)).toEqual([
      'forward',
      'back',
      'left',
      'right',
    ]);
    expect(directionOfArrow('KeyW')).toBeUndefined();
    expect(directionOfArrow('Numpad8')).toBeUndefined();
  });
});
