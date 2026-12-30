import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import { InvalidEnvironmentError, KNOWN_EXAMPLE_JWT_SECRETS, validateEnv } from './env.validation';

const VALID = {
  DATABASE_URL: 'postgresql://robofleet:s3cret-pw@127.0.0.1:5432/robofleet',
  REDIS_URL: 'redis://127.0.0.1:6379',
  REDIS_PASSWORD: 'redis-s3cret',
  JWT_SECRET: randomBytes(32).toString('hex'),
};

/** The JWT_SECRET value documented in the root .env.example. */
function exampleJwtSecret(): string {
  const text = readFileSync(join(__dirname, '..', '..', '..', '..', '.env.example'), 'utf8');
  const line = text.split(/\r?\n/).find((l) => l.startsWith('JWT_SECRET='));
  if (line === undefined) {
    throw new Error('.env.example has no JWT_SECRET line');
  }
  return line.slice('JWT_SECRET='.length);
}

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
    expect(env.ROBOT_CHANNEL_EMAIL).toBe('simulator@robofleet.local');
  });

  it.each([
    [undefined, []],
    ['', []],
    ['backend.robofleet.svc.cluster.local', ['backend.robofleet.svc.cluster.local']],
    [' backend, Backend.internal. ,', ['backend', 'Backend.internal.']],
  ])('reads BACKEND_ALLOWED_HOSTS=%s as a list of names', (value, names) => {
    const raw = value === undefined ? VALID : { ...VALID, BACKEND_ALLOWED_HOSTS: value };
    expect(validateEnv(raw).BACKEND_ALLOWED_HOSTS).toEqual(names);
  });

  it.each(['*', '*.example', 'http://backend', 'backend:3000', 'a b', 'ok.example,*'])(
    'refuses BACKEND_ALLOWED_HOSTS=%s',
    (value) => {
      expect(problemsOf({ ...VALID, BACKEND_ALLOWED_HOSTS: value })).toEqual([
        'BACKEND_ALLOWED_HOSTS must be a comma-separated list of host names, without scheme or port',
      ]);
    },
  );

  it('refuses a ROBOT_CHANNEL_EMAIL that is not an email', () => {
    expect(problemsOf({ ...VALID, ROBOT_CHANNEL_EMAIL: '' })).toHaveLength(1);
    expect(problemsOf({ ...VALID, ROBOT_CHANNEL_EMAIL: '*' })).toHaveLength(1);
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

  it.each(['DATABASE_URL', 'REDIS_URL', 'REDIS_PASSWORD', 'JWT_SECRET'])(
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
    for (const key of [
      'DATABASE_URL',
      'REDIS_URL',
      'REDIS_PASSWORD',
      'JWT_SECRET',
      'BACKEND_PORT',
    ]) {
      expect(message).toContain(key);
    }
    expect(message).not.toContain('hunter2');
  });

  describe('JWT_SECRET', () => {
    it('rejects a secret shorter than 32 characters', () => {
      const problems = problemsOf({ ...VALID, JWT_SECRET: 'x'.repeat(31) });
      expect(problems.some((p) => p.includes('JWT_SECRET'))).toBe(true);
    });

    it('accepts exactly 32 characters', () => {
      expect(validateEnv({ ...VALID, JWT_SECRET: 'k'.repeat(32) }).JWT_SECRET).toHaveLength(32);
    });

    it('lists the .env.example value as a known example secret', () => {
      expect(KNOWN_EXAMPLE_JWT_SECRETS).toContain(exampleJwtSecret());
    });

    it.each(['test', 'production'])(
      'refuses a known example secret when NODE_ENV=%s, without echoing it',
      (nodeEnv) => {
        const secret = exampleJwtSecret();
        const problems = problemsOf({ ...VALID, NODE_ENV: nodeEnv, JWT_SECRET: secret });
        expect(problems).toEqual([
          'JWT_SECRET is a published example value: set a unique random secret outside development',
        ]);
        expect(problems.join()).not.toContain(secret);
      },
    );

    it('allows the example secret in development only', () => {
      const env = validateEnv({
        ...VALID,
        NODE_ENV: 'development',
        JWT_SECRET: exampleJwtSecret(),
      });
      expect(env.NODE_ENV).toBe('development');
    });

    it('fails closed: an unset NODE_ENV does not unlock the example secret', () => {
      // NODE_ENV defaults to development for everything else, but a deployment that forgot to set it
      // must not run with a published secret.
      expect(problemsOf({ ...VALID, JWT_SECRET: exampleJwtSecret() })).toHaveLength(1);
    });
  });
});
