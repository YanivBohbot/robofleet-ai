import { describe, expect, it } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { ContractError, parseChatAnswer, parseLiveSnapshot, parseProblem } from './types';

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

  const base = { answer: 'x', refused: false, tools_used: [], correlation_id: 'c' };
  const proposal = {
    interrupt_id: 'v1:a',
    robot_id: 'rbt-sim-amr-0005',
    summary: 's',
    priority: 'high',
  };

  it('keeps a well-formed needs_approval and leaves it out when absent', () => {
    expect(parseChatAnswer({ ...base, needs_approval: proposal }).needs_approval).toEqual(proposal);
    expect('needs_approval' in parseChatAnswer(base)).toBe(false);
  });

  it('rejects a needs_approval with an unknown priority', () => {
    expect(() =>
      parseChatAnswer({ ...base, needs_approval: { ...proposal, priority: 'urgent' } }),
    ).toThrow(ContractError);
  });
});

describe('parseChatAnswer decision_outcome', () => {
  const base = { answer: 'x', refused: false, tools_used: [], correlation_id: 'c' };

  it('keeps a well-formed decision_outcome and rejects a malformed one', () => {
    const outcome = { decision: 'approve', robot_id: 'r', work_order_created: true };
    expect(parseChatAnswer({ ...base, decision_outcome: outcome }).decision_outcome).toEqual(
      outcome,
    );
    expect(() =>
      parseChatAnswer({ ...base, decision_outcome: { ...outcome, work_order_created: 'yes' } }),
    ).toThrow(ContractError);
  });
});

describe('parseProblem', () => {
  it('keeps the needs_approval extension of a 409 and drops a malformed one', () => {
    const proposal = { interrupt_id: 'v1:a', robot_id: 'r', summary: 's', priority: 'low' };
    expect(parseProblem({ status: 409, needs_approval: proposal })?.needs_approval).toEqual(
      proposal,
    );
    expect(parseProblem({ status: 409, needs_approval: { robot_id: 'r' } })).toEqual({
      status: 409,
    });
  });
});
