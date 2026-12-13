import { describe, expect, it } from 'vitest';

import {
  areaPath,
  monotonePath,
  nearestIndex,
  splitAtGaps,
  toPoint,
  valueDomain,
  valueTicks,
} from './chartGeometry';

/** Every number in an SVG path, in order. */
function numbers(path: string): number[] {
  return (path.match(/-?\d+(\.\d+)?/g) ?? []).map(Number);
}

describe('splitAtGaps', () => {
  it('breaks the series where neighbours are too far apart', () => {
    const series = [0, 1000, 2000, 9000, 10_000].map((t) => ({ t, v: 1 }));
    expect(splitAtGaps(series, 5000).map((run) => run.map((entry) => entry.t))).toEqual([
      [0, 1000, 2000],
      [9000, 10_000],
    ]);
    expect(splitAtGaps([], 5000)).toEqual([]);
  });
});

describe('valueDomain', () => {
  it('pads a flat series to the minimum span, on whole steps', () => {
    expect(valueDomain([50, 50])).toEqual({ min: 48, max: 52 });
  });

  it('contains every value', () => {
    const domain = valueDomain([41.3, 47.9, 44]);
    expect(domain.min).toBeLessThanOrEqual(41.3);
    expect(domain.max).toBeGreaterThanOrEqual(47.9);
    expect(domain.min % 2).toBe(0);
  });

  it('stays inside 0 to 100 and keeps its span at the edges', () => {
    expect(valueDomain([99.5, 100])).toEqual({ min: 94, max: 100 });
    expect(valueDomain([0, 0.5])).toEqual({ min: 0, max: 6 });
  });

  it('is the full range without data', () => {
    expect(valueDomain([])).toEqual({ min: 0, max: 100 });
  });

  it('gives evenly spaced ticks', () => {
    expect(valueTicks({ min: 40, max: 50 })).toEqual([40, 45, 50]);
    expect(valueTicks({ min: 5, max: 5 })).toEqual([5]);
  });
});

describe('toPoint', () => {
  it('maps time to x and value to y (up is higher)', () => {
    const frame = { width: 600, height: 200, t0: 0, t1: 60_000, domain: { min: 40, max: 50 } };
    expect(toPoint({ t: 0, v: 40 }, frame)).toEqual({ x: 0, y: 200 });
    expect(toPoint({ t: 60_000, v: 50 }, frame)).toEqual({ x: 600, y: 0 });
    expect(toPoint({ t: 30_000, v: 45 }, frame)).toEqual({ x: 300, y: 100 });
  });
});

describe('monotonePath', () => {
  it('handles 0, 1 and 2 points', () => {
    expect(monotonePath([])).toBe('');
    expect(monotonePath([{ x: 1, y: 2 }])).toBe('M1,2');
    expect(
      monotonePath([
        { x: 0, y: 0 },
        { x: 3, y: 3 },
      ]),
    ).toBe('M0,0 C1,1 2,2 3,3');
  });

  it('passes through every point', () => {
    const points = [
      { x: 0, y: 10 },
      { x: 10, y: 4 },
      { x: 20, y: 8 },
      { x: 30, y: 8 },
    ];
    const path = monotonePath(points);
    const values = numbers(path);
    // M x,y then per segment: c1 (2), c2 (2), end (2).
    expect(values.slice(0, 2)).toEqual([0, 10]);
    expect(values.slice(6, 8)).toEqual([10, 4]);
    expect(values.slice(12, 14)).toEqual([20, 8]);
    expect(values.slice(18, 20)).toEqual([30, 8]);
  });

  it('never overshoots: control points stay within each segment', () => {
    const points = [
      { x: 0, y: 0 },
      { x: 10, y: 9 },
      { x: 20, y: 10 },
      { x: 30, y: 0 },
      { x: 40, y: 1 },
    ];
    const values = numbers(monotonePath(points));
    for (let i = 0; i < points.length - 1; i += 1) {
      const a = points[i];
      const b = points[i + 1];
      if (a === undefined || b === undefined) throw new Error('bad fixture');
      const base = 2 + i * 6;
      const c1y = values[base + 1] ?? NaN;
      const c2y = values[base + 3] ?? NaN;
      const low = Math.min(a.y, b.y);
      const high = Math.max(a.y, b.y);
      for (const y of [c1y, c2y]) {
        expect(y).toBeGreaterThanOrEqual(low - 1e-9);
        expect(y).toBeLessThanOrEqual(high + 1e-9);
      }
    }
  });

  it('closes the area down to the baseline', () => {
    const area = areaPath(
      [
        { x: 0, y: 5 },
        { x: 10, y: 2 },
      ],
      20,
    );
    expect(area.endsWith('L10,20 L0,20 Z')).toBe(true);
    expect(areaPath([{ x: 0, y: 5 }], 20)).toBe('');
  });
});

describe('nearestIndex', () => {
  const series = [0, 1000, 2000, 4000].map((t) => ({ t, v: 0 }));

  it('finds the closest entry by time', () => {
    expect(nearestIndex(series, -50)).toBe(0);
    expect(nearestIndex(series, 400)).toBe(0);
    expect(nearestIndex(series, 600)).toBe(1);
    expect(nearestIndex(series, 3100)).toBe(3);
    expect(nearestIndex(series, 9000)).toBe(3);
  });

  it('is -1 for an empty series', () => {
    expect(nearestIndex([], 10)).toBe(-1);
  });
});
