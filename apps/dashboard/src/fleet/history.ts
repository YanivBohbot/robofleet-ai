import type { FleetKpis } from './kpis';

/**
 * Session history of the fleet summary, kept in memory only. One sample per successful poll
 * (about 1 per second), stamped with the BROWSER clock at which the snapshot was received: the
 * chart is "since you logged in", so it never mixes in the simulator clock.
 *
 * The buffer is bounded twice: by age (HISTORY_WINDOW_MS) and by count (HISTORY_MAX_SAMPLES), so a
 * long session never grows it. The first sample of the session is kept apart as the baseline of
 * the "since login" deltas, so it survives eviction.
 */

/** The chart's longest range: 10 minutes. */
export const HISTORY_WINDOW_MS = 10 * 60 * 1000;
/** 10 min at 1 poll/s, with headroom for jitter. */
export const HISTORY_MAX_SAMPLES = 720;
/** A hole longer than this (background tab, failed polls) breaks the line instead of bridging it. */
export const HISTORY_GAP_MS = 5000;

export interface FleetSample {
  /** Browser clock, epoch ms, when the snapshot was received. */
  t: number;
  averageBattery: number | null;
  online: number;
  moving: number;
  charging: number;
  inError: number;
  possiblyStale: number;
}

export interface SessionHistory {
  /** First sample of the session; never evicted. Null until the first poll. */
  baseline: FleetSample | null;
  /** Oldest first, strictly increasing `t`. */
  samples: readonly FleetSample[];
}

export const EMPTY_HISTORY: SessionHistory = { baseline: null, samples: [] };

export function sampleFromKpis(kpis: FleetKpis, receivedAtMs: number): FleetSample {
  return {
    t: receivedAtMs,
    averageBattery: kpis.averageBattery,
    online: kpis.online,
    moving: kpis.moving,
    charging: kpis.charging,
    inError: kpis.inError,
    possiblyStale: kpis.possiblyStale,
  };
}

/**
 * Adds a sample and evicts what is out of the window. A sample that is not newer than the last
 * one is ignored and the same object is returned, so a repeated call (React StrictMode runs
 * effects twice in dev) never duplicates a point.
 */
export function appendSample(
  history: SessionHistory,
  sample: FleetSample,
  windowMs = HISTORY_WINDOW_MS,
  maxSamples = HISTORY_MAX_SAMPLES,
): SessionHistory {
  const last = history.samples.at(-1);
  if (last !== undefined && sample.t <= last.t) {
    return history;
  }
  const oldestKept = sample.t - windowMs;
  const kept = history.samples.filter((entry) => entry.t >= oldestKept);
  kept.push(sample);
  const bounded = kept.length > maxSamples ? kept.slice(kept.length - maxSamples) : kept;
  return { baseline: history.baseline ?? sample, samples: bounded };
}

/** The samples of the last `rangeMs`, ending at the newest sample. */
export function samplesInRange(
  samples: readonly FleetSample[],
  rangeMs: number,
): readonly FleetSample[] {
  const last = samples.at(-1);
  if (last === undefined) {
    return [];
  }
  const from = last.t - rangeMs;
  return samples.filter((entry) => entry.t >= from);
}

export type CountKey = 'online' | 'moving' | 'charging' | 'inError' | 'possiblyStale';

/**
 * Change since the baseline, or null when there is nothing honest to show: no baseline yet, no
 * value on either side, or no change (rounded to whole units: robots, or battery points).
 */
export function sessionDelta(
  baseline: FleetSample | null,
  current: FleetSample | null,
  key: CountKey | 'averageBattery',
): number | null {
  if (baseline === null || current === null) {
    return null;
  }
  const before = baseline[key];
  const now = current[key];
  if (before === null || now === null) {
    return null;
  }
  const delta = Math.round(now - before);
  return delta === 0 ? null : delta;
}

/** "+2" or "−3" (a real minus sign). */
export function formatSigned(delta: number): string {
  return delta > 0 ? `+${String(delta)}` : `−${String(Math.abs(delta))}`;
}
