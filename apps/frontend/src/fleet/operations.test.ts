import { describe, expect, it } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { isInMotion, operationsOrder } from './operations';

describe('operationsOrder', () => {
  it('puts robots on a mission first, then moving ones, then the rest', () => {
    const { items } = snapshotFixture();
    expect(operationsOrder(items).map((r) => [r.robot_id, r.operational_status])).toEqual([
      ['rbt-sim-amr-0004', 'EXECUTING_MISSION'],
      ['rbt-sim-amr-0001', 'MOVING'],
      ['rbt-sim-amr-0002', 'CHARGING'],
      ['rbt-sim-amr-0003', 'IDLE'],
      ['rbt-sim-amr-0005', null],
    ]);
    expect(items.filter(isInMotion).map((r) => r.robot_id)).toEqual([
      'rbt-sim-amr-0001',
      'rbt-sim-amr-0004',
    ]);
  });
});
