import { describe, expect, it } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { ContractError, parseChatAnswer, parseLiveSnapshot } from './types';

describe('parseLiveSnapshot', () => {
  it('accepts a contract-shaped snapshot unchanged', () => {
    const snapshot = snapshotFixture();
    expect(parseLiveSnapshot(JSON.parse(JSON.stringify(snapshot)))).toEqual(snapshot);
  });

  it('rejects an unknown connectivity value', () => {
    const snapshot = snapshotFixture() as unknown as { items: Record<string, unknown>[] };
    const first = snapshot.items[0];
    if (first !== undefined) {
      first.connectivity = 'MAYBE';
    }
    expect(() => parseLiveSnapshot(snapshot)).toThrow(ContractError);
  });

  it('rejects a non-numeric battery value', () => {
    const snapshot = snapshotFixture() as unknown as { items: Record<string, unknown>[] };
    const first = snapshot.items[0];
    if (first !== undefined) {
      first.battery_percentage = '87';
    }
    expect(() => parseLiveSnapshot(snapshot)).toThrow(ContractError);
  });

  it('treats a partial pose as unknown', () => {
    const snapshot = snapshotFixture() as unknown as { items: Record<string, unknown>[] };
    const first = snapshot.items[0];
    if (first !== undefined) {
      first.pose = { frame_id: 'map', x_m: 1, y_m: 2 };
    }
    expect(parseLiveSnapshot(snapshot).items[0]?.pose).toBeNull();
  });
});

describe('parseChatAnswer', () => {
  it('rejects tools_used that are not strings', () => {
    expect(() =>
      parseChatAnswer({ answer: 'x', refused: false, tools_used: [1], correlation_id: 'c' }),
    ).toThrow(ContractError);
  });
});
