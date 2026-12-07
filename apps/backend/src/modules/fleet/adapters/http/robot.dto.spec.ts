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
    // The largest array that fits the 100 KB body limit. class-validator's @ArrayUnique (indexOf in
    // a filter) took about 730 ms on it here, blocking the event loop; this DTO under 150 ms alone and
    // about 160 ms with the whole suite running in parallel. A loose bound, so it is not flaky; the test
    // above pins the constraint itself (`uniqueItems`, not class-validator's `arrayUnique`).
    const capabilities = Array.from({ length: 12_000 }, (_, i) => `c${String(i)}`);

    const started = performance.now();
    const failed = await failedConstraints({ ...VALID, capabilities });
    const elapsedMs = performance.now() - started;

    expect(failed).toEqual(['capabilities.arrayMaxSize', 'capabilities.isIn']);
    expect(elapsedMs).toBeLessThan(500);
  });
});
