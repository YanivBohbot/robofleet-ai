import { InvalidEnvironmentError, validateEnv } from './env.validation';

const VALID = {
  DATABASE_URL: 'postgresql://robofleet:s3cret-pw@127.0.0.1:5432/robofleet',
  REDIS_URL: 'redis://127.0.0.1:6379',
  REDIS_PASSWORD: 'redis-s3cret',
};

function problemsOf(raw: Record<string, unknown>): readonly string[] {
  try {
    validateEnv(raw);
  } catch (error) {
    if (error instanceof InvalidEnvironmentError) {
      return error.problems;
    }
    throw error;
  }
  throw new Error('expected validateEnv to throw');
}

describe('validateEnv', () => {
  it('applies local-development defaults', () => {
    const env = validateEnv(VALID);
    expect(env.NODE_ENV).toBe('development');
    expect(env.BACKEND_HOST).toBe('127.0.0.1');
    expect(env.BACKEND_PORT).toBe(3000);
    expect(env.LOG_LEVEL).toBe('info');
  });

  it('converts the port from a string to a number', () => {
    expect(validateEnv({ ...VALID, BACKEND_PORT: '4100' }).BACKEND_PORT).toBe(4100);
  });

  it('accepts the postgres:// scheme and a rediss:// (TLS) URL', () => {
    const env = validateEnv({
      ...VALID,
      DATABASE_URL: 'postgres://u:p@db.internal:5432/x',
      REDIS_URL: 'rediss://cache.internal:6380',
    });
    expect(env.DATABASE_URL).toBe('postgres://u:p@db.internal:5432/x');
  });

  it.each(['DATABASE_URL', 'REDIS_URL', 'REDIS_PASSWORD'])(
    'fails fast when %s is missing',
    (key) => {
      const raw = Object.fromEntries(Object.entries(VALID).filter(([k]) => k !== key));
      expect(problemsOf(raw).some((p) => p.includes(key))).toBe(true);
    },
  );

  it.each([
    ['BACKEND_PORT', 'not-a-port'],
    ['BACKEND_PORT', '70000'],
    ['BACKEND_PORT', '0'],
    ['LOG_LEVEL', 'verbose'],
    ['NODE_ENV', 'staging'],
    ['DATABASE_URL', 'mysql://u:p@127.0.0.1/x'],
    ['REDIS_URL', 'http://127.0.0.1:6379'],
  ])('rejects %s=%s', (key, value) => {
    expect(problemsOf({ ...VALID, [key]: value }).some((p) => p.includes(key))).toBe(true);
  });

  it('reports every problem at once, without echoing any value', () => {
    const error = (() => {
      try {
        validateEnv({ DATABASE_URL: 'mysql://root:hunter2@127.0.0.1/x', BACKEND_PORT: 'x' });
      } catch (e) {
        return e as Error;
      }
      return undefined;
    })();
    expect(error).toBeInstanceOf(InvalidEnvironmentError);
    const message = error?.message ?? '';
    for (const key of ['DATABASE_URL', 'REDIS_URL', 'REDIS_PASSWORD', 'BACKEND_PORT']) {
      expect(message).toContain(key);
    }
    expect(message).not.toContain('hunter2');
  });
});
