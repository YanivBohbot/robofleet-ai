/**
 * Geometry of the session chart, in plain numbers (no chart library). The SVG uses a fixed
 * viewBox; the component stretches it and keeps strokes crisp with `vector-effect`.
 */

export interface Point {
  x: number;
  y: number;
}

export interface TimedValue {
  t: number;
  v: number;
}

/**
 * Splits a series where two neighbours are more than `gapMs` apart, so a hole in the data (a
 * hidden tab, failed polls) is drawn as a hole, not as a straight bridge.
 */
export function splitAtGaps(series: readonly TimedValue[], gapMs: number): TimedValue[][] {
  const runs: TimedValue[][] = [];
  let run: TimedValue[] = [];
  for (const entry of series) {
    const previous = run.at(-1);
    if (previous !== undefined && entry.t - previous.t > gapMs) {
      runs.push(run);
      run = [];
    }
    run.push(entry);
  }
  if (run.length > 0) {
    runs.push(run);
  }
  return runs;
}

export interface ValueDomain {
  min: number;
  max: number;
}

/**
 * Y domain around the data, padded, at least `minSpan` wide, rounded out to whole steps of
 * `step`, and clamped to [floor, ceiling] (0 to 100 for a battery percentage).
 */
export function valueDomain(
  values: readonly number[],
  { minSpan = 4, step = 2, floor = 0, ceiling = 100 } = {},
): ValueDomain {
  if (values.length === 0) {
    return { min: floor, max: ceiling };
  }
  let low = Math.min(...values);
  let high = Math.max(...values);
  const pad = Math.max((high - low) * 0.15, (minSpan - (high - low)) / 2, 0);
  low -= pad;
  high += pad;
  let min = Math.floor(low / step) * step;
  let max = Math.ceil(high / step) * step;
  if (min < floor) {
    max = Math.min(ceiling, max + (floor - min));
    min = floor;
  }
  if (max > ceiling) {
    min = Math.max(floor, min - (max - ceiling));
    max = ceiling;
  }
  return { min, max };
}

/** Three evenly spaced tick values from min to max (both ends included). */
export function valueTicks({ min, max }: ValueDomain, count = 3): number[] {
  if (count < 2 || max === min) {
    return [min];
  }
  return Array.from({ length: count }, (_, i) => min + ((max - min) * i) / (count - 1));
}

export interface Frame {
  width: number;
  height: number;
  /** Time at the left and right edges, epoch ms. */
  t0: number;
  t1: number;
  domain: ValueDomain;
}

export function toPoint(entry: TimedValue, frame: Frame): Point {
  const spanT = Math.max(1, frame.t1 - frame.t0);
  const spanV = Math.max(1e-9, frame.domain.max - frame.domain.min);
  return {
    x: ((entry.t - frame.t0) / spanT) * frame.width,
    y: frame.height - ((entry.v - frame.domain.min) / spanV) * frame.height,
  };
}

function fmt(value: number): string {
  return Number(value.toFixed(2)).toString();
}

/**
 * Monotone cubic interpolation (Fritsch-Carlson): a smooth curve through every point that never
 * overshoots, so the drawn line never shows a value the data does not have. Points must be
 * sorted by x. One point gives a move only; two give a straight line.
 */
export function monotonePath(points: readonly Point[]): string {
  const n = points.length;
  const first = points[0];
  if (first === undefined) {
    return '';
  }
  if (n === 1) {
    return `M${fmt(first.x)},${fmt(first.y)}`;
  }
  const dx: number[] = [];
  const slope: number[] = [];
  for (let i = 0; i < n - 1; i += 1) {
    const a = points[i] as Point;
    const b = points[i + 1] as Point;
    const h = b.x - a.x;
    dx.push(h);
    slope.push(h === 0 ? 0 : (b.y - a.y) / h);
  }
  // Tangents: the harmonic mean of neighbouring slopes, zero at a local extremum.
  const tangent: number[] = new Array<number>(n).fill(0);
  tangent[0] = slope[0] ?? 0;
  tangent[n - 1] = slope[n - 2] ?? 0;
  for (let i = 1; i < n - 1; i += 1) {
    const s0 = slope[i - 1] ?? 0;
    const s1 = slope[i] ?? 0;
    if (s0 * s1 <= 0) {
      tangent[i] = 0;
    } else {
      const h0 = dx[i - 1] ?? 0;
      const h1 = dx[i] ?? 0;
      const w1 = 2 * h1 + h0;
      const w2 = h1 + 2 * h0;
      tangent[i] = (w1 + w2) / (w1 / s0 + w2 / s1);
    }
  }
  let path = `M${fmt(first.x)},${fmt(first.y)}`;
  for (let i = 0; i < n - 1; i += 1) {
    const a = points[i] as Point;
    const b = points[i + 1] as Point;
    const h = (dx[i] ?? 0) / 3;
    const c1 = { x: a.x + h, y: a.y + (tangent[i] ?? 0) * h };
    const c2 = { x: b.x - h, y: b.y - (tangent[i + 1] ?? 0) * h };
    path += ` C${fmt(c1.x)},${fmt(c1.y)} ${fmt(c2.x)},${fmt(c2.y)} ${fmt(b.x)},${fmt(b.y)}`;
  }
  return path;
}

/** The line closed down to the baseline, for the area fill under it. */
export function areaPath(points: readonly Point[], baselineY: number): string {
  const first = points[0];
  const last = points.at(-1);
  if (first === undefined || last === undefined || points.length < 2) {
    return '';
  }
  return `${monotonePath(points)} L${fmt(last.x)},${fmt(baselineY)} L${fmt(first.x)},${fmt(baselineY)} Z`;
}

/** Index of the entry nearest to time `t` (entries sorted by t), or -1 when empty. */
export function nearestIndex(series: readonly TimedValue[], t: number): number {
  if (series.length === 0) {
    return -1;
  }
  let lo = 0;
  let hi = series.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if ((series[mid] as TimedValue).t < t) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  const after = series[lo] as TimedValue;
  const before = series[lo - 1];
  if (before !== undefined && t - before.t <= after.t - t) {
    return lo - 1;
  }
  return lo;
}
