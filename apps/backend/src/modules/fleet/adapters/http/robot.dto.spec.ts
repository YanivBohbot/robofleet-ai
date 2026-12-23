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
    // than the 16x a quadratic check would. The two sizes are timed in turn, five times, after a
    // warm-up run, and the fastest run of each is kept: a load spike or a GC pause then has to hit
    // all five runs of one size to move the ratio. A ratio of 8.26 was seen once on a CI runner
    // with three runs per size, timed one size after the other.
    // The test above pins the constraint itself (`uniqueItems`, not class-validator's `arrayUnique`).
    const capabilitiesOf = (length: number): string[] =>
      Array.from({ length }, (_, i) => `c${String(i)}`);
    const timeMs = async (capabilities: string[]): Promise<number> => {
      const started = performance.now();
      const failed = await failedConstraints({ ...VALID, capabilities });
      const elapsed = performance.now() - started;
      expect(failed).toEqual(['capabilities.arrayMaxSize', 'capabilities.isIn']);
      return elapsed;
    };
    const smallArray = capabilitiesOf(3_000);
    const largeArray = capabilitiesOf(12_000);

    await timeMs(largeArray); // warm-up: JIT and the validator's metadata, not measured
    let small = Number.POSITIVE_INFINITY;
    let large = Number.POSITIVE_INFINITY;
    for (let run = 0; run < 5; run += 1) {
      small = Math.min(small, await timeMs(smallArray));
      large = Math.min(large, await timeMs(largeArray));
    }

    // Measured: about 4 for this DTO, 12 to 18 with an indexOf check in its place. The
    // floor on `small` keeps a sub-millisecond timer reading from making the ratio meaningless.
    expect(large / Math.max(small, 1)).toBeLessThan(9);
  });
});
