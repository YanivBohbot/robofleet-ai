// Nest loads it in the app; a plain DTO test must load it for @Type() (class-transformer).
import 'reflect-metadata';

import { plainToInstance } from 'class-transformer';
import { validate } from 'class-validator';

import { CAPABILITIES } from '../../domain/robot';
import { RegisterRobotDto } from './robot.dto';

const VALID = {
  serial_number: 'SIM-AMR-0001',
  model: 'sim-amr-v1',
  site_id: 'warehouse-1',
  capabilities: ['navigate'],
};

async function failedConstraints(body: object): Promise<string[]> {
  const errors = await validate(plainToInstance(RegisterRobotDto, body), {
    whitelist: true,
    forbidNonWhitelisted: true,
  });
  return errors
    .flatMap((e) => Object.keys(e.constraints ?? {}).map((c) => `${e.property}.${c}`))
    .sort();
}

describe('RegisterRobotDto capabilities', () => {
  it('accepts every capability once', async () => {
    await expect(failedConstraints({ ...VALID, capabilities: [...CAPABILITIES] })).resolves.toEqual(
      [],
    );
  });

  it('rejects a duplicate (uniqueItems) and more items than there are capabilities', async () => {
    await expect(
      failedConstraints({ ...VALID, capabilities: ['navigate', 'navigate'] }),
    ).resolves.toEqual(['capabilities.uniqueItems']);
    await expect(
      failedConstraints({ ...VALID, capabilities: [...CAPABILITIES, 'navigate'] }),
    ).resolves.toEqual(['capabilities.arrayMaxSize', 'capabilities.uniqueItems']);
  });

  it('validates a 12,000-item array of distinct strings in linear time', async () => {
    // 12,000 items is the largest array that fits the 100 KB body limit. class-validator's
    // @ArrayUnique (indexOf in a filter) is quadratic: about 730 ms on it, blocking the event loop.
    // A fixed millisecond bound failed under load (the pre-push hook runs Jest next to vitest and
    // pytest), so this test checks how the time grows instead: 4x the items must cost far less
    // than the 16x a quadratic check would. The fastest of three runs filters out load spikes.
    // The test above pins the constraint itself (`uniqueItems`, not class-validator's `arrayUnique`).
    const fastestMs = async (length: number): Promise<number> => {
      const capabilities = Array.from({ length }, (_, i) => `c${String(i)}`);
      let best = Number.POSITIVE_INFINITY;
      for (let run = 0; run < 3; run += 1) {
        const started = performance.now();
        const failed = await failedConstraints({ ...VALID, capabilities });
        best = Math.min(best, performance.now() - started);
        expect(failed).toEqual(['capabilities.arrayMaxSize', 'capabilities.isIn']);
      }
      return best;
    };

    const small = await fastestMs(3_000);
    const large = await fastestMs(12_000);

    // Measured: about 4 for this DTO, about 12 with an indexOf check in its place. The floor on
    // `small` keeps a sub-millisecond timer reading from making the ratio meaningless.
    expect(large / Math.max(small, 1)).toBeLessThan(8);
  });
});
