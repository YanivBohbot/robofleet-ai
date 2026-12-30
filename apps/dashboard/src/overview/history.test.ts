import { describe, expect, it } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { newestSeenAtMs } from '../fleet/freshness';
import {
  EMPTY_HISTORY,
  appendSample,
  formatSigned,
  sampleFromKpis,
  samplesInRange,
  sessionDelta,
  type FleetSample,
} from './history';
import { computeFleetKpis } from './kpis';

function sample(t: number, patch: Partial<FleetSample> = {}): FleetSample {
  return {
    t,
    averageBattery: 50,
    online: 5,
    moving: 2,
    charging: 1,
    inError: 0,
    possiblyStale: 0,
    ...patch,
  };
}

describe('sampleFromKpis', () => {
  it('copies the summary and stamps the receive time', () => {
    const { items } = snapshotFixture();
    const kpis = computeFleetKpis(items, newestSeenAtMs(items));
    expect(sampleFromKpis(kpis, 1234)).toEqual({
      t: 1234,
      averageBattery: kpis.averageBattery,
      online: 4,
      moving: 2,
      charging: 1,
      inError: 0,
      possiblyStale: 1,
    });
  });
});

describe('appendSample', () => {
  it('keeps the first sample as the baseline', () => {
    let history = appendSample(EMPTY_HISTORY, sample(1000, { averageBattery: 80 }));
    history = appendSample(history, sample(2000, { averageBattery: 79 }));
    expect(history.baseline?.t).toBe(1000);
    expect(history.samples.map((entry) => entry.t)).toEqual([1000, 2000]);
  });

  it('ignores a sample that is not newer (StrictMode runs effects twice)', () => {
    const once = appendSample(EMPTY_HISTORY, sample(1000));
    const twice = appendSample(once, sample(1000));
    const older = appendSample(once, sample(900));
    expect(twice).toBe(once);
    expect(older).toBe(once);
    expect(once.samples).toHaveLength(1);
  });

  it('evicts samples older than the window but keeps the baseline', () => {
    let history = EMPTY_HISTORY;
    for (let t = 0; t <= 20_000; t += 1000) {
      history = appendSample(history, sample(t), 10_000);
    }
    expect(history.samples[0]?.t).toBe(10_000);
    expect(history.samples.at(-1)?.t).toBe(20_000);
    expect(history.baseline?.t).toBe(0);
  });

  it('is bounded in count too', () => {
    let history = EMPTY_HISTORY;
    for (let t = 1; t <= 50; t += 1) {
      history = appendSample(history, sample(t), 1_000_000, 10);
    }
    expect(history.samples).toHaveLength(10);
    expect(history.samples[0]?.t).toBe(41);
  });

  it('does not mutate the previous history', () => {
    const first = appendSample(EMPTY_HISTORY, sample(1000));
    appendSample(first, sample(2000));
    expect(first.samples).toHaveLength(1);
  });
});

describe('samplesInRange', () => {
  it('keeps the samples of the last range, ending at the newest', () => {
    const samples = [sample(0), sample(30_000), sample(50_000), sample(90_000)];
    expect(samplesInRange(samples, 60_000).map((entry) => entry.t)).toEqual([
      30_000, 50_000, 90_000,
    ]);
    expect(samplesInRange([], 60_000)).toEqual([]);
  });
});

describe('sessionDelta', () => {
  it('is the rounded change since the baseline', () => {
    expect(sessionDelta(sample(0, { moving: 1 }), sample(1, { moving: 3 }), 'moving')).toBe(2);
    expect(
      sessionDelta(
        sample(0, { averageBattery: 80 }),
        sample(1, { averageBattery: 76.6 }),
        'averageBattery',
      ),
    ).toBe(-3);
  });

  it('is null when there is no change, no baseline or no value', () => {
    expect(sessionDelta(sample(0), sample(1), 'online')).toBeNull();
    expect(
      sessionDelta(
        sample(0, { averageBattery: 80 }),
        sample(1, { averageBattery: 80.4 }),
        'averageBattery',
      ),
    ).toBeNull();
    expect(sessionDelta(null, sample(1), 'online')).toBeNull();
    expect(sessionDelta(sample(0), null, 'online')).toBeNull();
    expect(
      sessionDelta(sample(0, { averageBattery: null }), sample(1), 'averageBattery'),
    ).toBeNull();
  });

  it('formats with a sign', () => {
    expect(formatSigned(2)).toBe('+2');
    expect(formatSigned(-3)).toBe('−3');
  });
});
