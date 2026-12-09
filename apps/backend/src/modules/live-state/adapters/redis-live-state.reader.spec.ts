import { LiveStateUnavailableError } from '../domain/errors';
import { RedisLiveStateReader, liveRobotKey, type HashPipeline } from './redis-live-state.reader';

const VALID = {
  connectivity: 'ONLINE',
  x_m: '1.5',
  last_seen_at: '2026-12-09T09:59:59.500Z',
  last_sequence: '7',
  updated_at: '2026-12-09T09:59:59.510Z',
};

/** node-redis gives an ErrorReply (an Error subclass) for a command that failed in a pipeline. */
class ErrorReply extends Error {}

function setup(replies: (keys: readonly string[]) => Promise<readonly unknown[]>) {
  const calls: (readonly string[])[] = [];
  const pipeline: HashPipeline = (keys) => {
    calls.push(keys);
    return replies(keys);
  };
  const logger = { warn: jest.fn() };
  const reader = new RedisLiveStateReader(pipeline, logger);
  return { calls, logger, reader };
}

function warnings(logger: { warn: jest.Mock }): unknown[] {
  return logger.warn.mock.calls.map((call: unknown[]) => call[0]);
}

describe('RedisLiveStateReader', () => {
  it('reads every hash in ONE pipeline call, with the live:v1 keys in request order', async () => {
    const { calls, reader } = setup((keys) => Promise.resolve(keys.map(() => VALID)));

    await reader.readMany(['rbt-b', 'rbt-a']);

    expect(calls).toEqual([['live:v1:robot:rbt-b', 'live:v1:robot:rbt-a']]);
    expect(liveRobotKey('rbt-x')).toBe('live:v1:robot:rbt-x');
  });

  it('does not call Redis for an empty list', async () => {
    const { calls, reader } = setup(() => Promise.resolve([]));

    expect(await reader.readMany([])).toEqual(new Map());
    expect(calls).toEqual([]);
  });

  it('returns the validated known fields of a hash, dropping unknown fields', async () => {
    const { reader, logger } = setup(() => Promise.resolve([{ ...VALID, extra: 'x' }]));

    expect(await reader.readMany(['rbt-a'])).toEqual(new Map([['rbt-a', VALID]]));
    expect(logger.warn).not.toHaveBeenCalled();
  });

  it('maps a missing key (HGETALL gives an empty object) to null, without a warning', async () => {
    const { reader, logger } = setup(() => Promise.resolve([{}]));

    expect(await reader.readMany(['rbt-a'])).toEqual(new Map([['rbt-a', null]]));
    expect(logger.warn).not.toHaveBeenCalled();
  });

  it('maps an invalid hash to null and warns with robot_id and the problems, never the values', async () => {
    const { reader, logger } = setup(() =>
      Promise.resolve([
        { ...VALID, x_m: 'NaN', charging: 'leaked-value' },
        { ...VALID, x_m: '2' },
      ]),
    );

    const result = await reader.readMany(['rbt-bad', 'rbt-good']);

    expect(result.get('rbt-bad')).toBeNull();
    expect(result.get('rbt-good')).toEqual({ ...VALID, x_m: '2' });
    expect(warnings(logger)).toEqual([
      { robot_id: 'rbt-bad', problems: ['x_m: pattern', 'charging: enum'] },
    ]);
    expect(JSON.stringify(logger.warn.mock.calls)).not.toMatch(/NaN|leaked-value/);
  });

  it('maps a key of the wrong type (WRONGTYPE) to null with a warning; the others still load', async () => {
    const { reader, logger } = setup(() =>
      Promise.resolve([
        new ErrorReply('WRONGTYPE Operation against a key holding the wrong kind of value'),
        VALID,
      ]),
    );

    const result = await reader.readMany(['rbt-bad', 'rbt-good']);

    expect(result).toEqual(
      new Map([
        ['rbt-bad', null],
        ['rbt-good', VALID],
      ]),
    );
    expect(warnings(logger)).toEqual([{ robot_id: 'rbt-bad', problems: ['(key): WRONGTYPE'] }]);
  });

  it('rejects with LiveStateUnavailableError when Redis answers another error for a key', async () => {
    const { reader, logger } = setup(() =>
      Promise.resolve([new ErrorReply('LOADING Redis is loading the dataset in memory'), VALID]),
    );

    await expect(reader.readMany(['rbt-a', 'rbt-b'])).rejects.toBeInstanceOf(
      LiveStateUnavailableError,
    );
    expect(warnings(logger)).toEqual([
      { error_type: 'Error', reason: 'LOADING Redis is loading the dataset in memory' },
    ]);
  });

  it('rejects with LiveStateUnavailableError when the pipeline fails, and logs only server-side', async () => {
    class ClientOfflineError extends Error {
      override name = 'ClientOfflineError';
    }
    const { reader, logger } = setup(() =>
      Promise.reject(new ClientOfflineError('The client is offline')),
    );

    const attempt = reader.readMany(['rbt-a']);

    await expect(attempt).rejects.toBeInstanceOf(LiveStateUnavailableError);
    await expect(attempt).rejects.toThrow('The live-state store is unavailable.');
    expect(warnings(logger)).toEqual([
      { error_type: 'ClientOfflineError', reason: 'The client is offline' },
    ]);
  });

  it('rejects when the reply count does not match the request (never misattributes a hash)', async () => {
    const { reader } = setup(() => Promise.resolve([VALID]));

    await expect(reader.readMany(['rbt-a', 'rbt-b'])).rejects.toBeInstanceOf(
      LiveStateUnavailableError,
    );
  });
});
