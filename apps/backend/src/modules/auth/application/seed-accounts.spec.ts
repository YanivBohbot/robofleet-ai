import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import type { User } from '../domain/user';
import type { PasswordHasher, UserRepository } from './ports';
import {
  InvalidSeedConfigError,
  KNOWN_EXAMPLE_SEED_PASSWORDS,
  readSeedAccounts,
  seedUsers,
} from './seed-accounts';

/** The SEED_*_PASSWORD values published in the root .env.example. */
function exampleSeedPasswords(): Record<string, string> {
  const text = readFileSync(
    join(__dirname, '..', '..', '..', '..', '..', '..', '.env.example'),
    'utf8',
  );
  const entries = text
    .split(/\r?\n/)
    .filter((line) => /^SEED_[A-Z_]+_PASSWORD=/.test(line))
    .map((line) => {
      const at = line.indexOf('=');
      return [line.slice(0, at), line.slice(at + 1)] as const;
    });
  return Object.fromEntries(entries);
}

const GOOD = {
  SEED_ADMIN_PASSWORD: 'admin-password-123',
  SEED_FLEET_OPERATOR_PASSWORD: 'operator-password-123',
  SEED_ROBOTICS_ENGINEER_PASSWORD: 'robotics-password-123',
  SEED_MAINTENANCE_ENGINEER_PASSWORD: 'maintenance-password-123',
  SEED_OBSERVER_PASSWORD: 'observer-password-123',
};

function problemsOf(env: Record<string, string | undefined>): readonly string[] {
  try {
    readSeedAccounts(env);
  } catch (error) {
    if (error instanceof InvalidSeedConfigError) {
      return error.problems;
    }
    throw error;
  }
  throw new Error('expected readSeedAccounts to throw');
}

describe('readSeedAccounts', () => {
  it('returns exactly one account per role, with a stable lowercase email', () => {
    const accounts = readSeedAccounts(GOOD);

    expect(accounts.map((a) => [a.email, a.role])).toEqual([
      ['admin@robofleet.local', 'ADMIN'],
      ['fleet-operator@robofleet.local', 'FLEET_OPERATOR'],
      ['robotics-engineer@robofleet.local', 'ROBOTICS_ENGINEER'],
      ['maintenance-engineer@robofleet.local', 'MAINTENANCE_ENGINEER'],
      ['observer@robofleet.local', 'OBSERVER'],
    ]);
    expect(accounts[0]?.password).toBe('admin-password-123');
  });

  it.each(Object.keys(GOOD))('refuses to run when %s is missing', (key) => {
    const env = { ...GOOD, [key]: undefined };

    expect(problemsOf(env)).toEqual([`${key} is missing`]);
  });

  it('refuses a password shorter than 12 characters and one longer than login accepts', () => {
    const problems = problemsOf({
      ...GOOD,
      SEED_ADMIN_PASSWORD: 'short-pw-11',
      SEED_OBSERVER_PASSWORD: 'x'.repeat(257),
    });

    expect(problems).toEqual([
      'SEED_ADMIN_PASSWORD must be at least 12 characters',
      'SEED_OBSERVER_PASSWORD must be at most 256 characters',
    ]);
  });

  it('accepts exactly 12 characters', () => {
    expect(() => readSeedAccounts({ ...GOOD, SEED_ADMIN_PASSWORD: '123456789012' })).not.toThrow();
  });

  it('lists every problem at once and never echoes a password', () => {
    const error = (() => {
      try {
        readSeedAccounts({ SEED_ADMIN_PASSWORD: 'hunter2' });
      } catch (e) {
        return e as Error;
      }
      return undefined;
    })();

    expect(error).toBeInstanceOf(InvalidSeedConfigError);
    expect((error as InvalidSeedConfigError).problems).toHaveLength(5);
    expect(error?.message).not.toContain('hunter2');
  });
});

describe('readSeedAccounts with the published example passwords', () => {
  const examples = exampleSeedPasswords();

  it('.env.example publishes one password per role, all in KNOWN_EXAMPLE_SEED_PASSWORDS', () => {
    expect(Object.keys(examples).sort()).toEqual(Object.keys(GOOD).sort());
    for (const value of Object.values(examples)) {
      expect(KNOWN_EXAMPLE_SEED_PASSWORDS).toContain(value);
    }
  });

  it.each([undefined, 'test', 'production'])(
    'refuses them when NODE_ENV=%s, naming the variables but never the values',
    (nodeEnv) => {
      const problems = problemsOf({ ...examples, NODE_ENV: nodeEnv });

      expect(problems).toEqual(
        Object.keys(GOOD).map(
          (key) => `${key} is a published example value: set your own password outside development`,
        ),
      );
      for (const value of Object.values(examples)) {
        expect(problems.join()).not.toContain(value);
      }
    },
  );

  it('refuses a single published password mixed with private ones', () => {
    const problems = problemsOf({
      ...GOOD,
      SEED_ADMIN_PASSWORD: examples.SEED_ADMIN_PASSWORD,
      NODE_ENV: 'production',
    });

    expect(problems).toEqual([
      'SEED_ADMIN_PASSWORD is a published example value: set your own password outside development',
    ]);
  });

  it('accepts them when NODE_ENV is explicitly development (local dev with the copied .env)', () => {
    expect(readSeedAccounts({ ...examples, NODE_ENV: 'development' })).toHaveLength(5);
  });
});

describe('seedUsers', () => {
  /** In-memory repository keyed by email, like the unique index. */
  function fakeRepository(): UserRepository & { rows: Map<string, User> } {
    const rows = new Map<string, User>();
    return {
      rows,
      findByEmail: (email) => Promise.resolve(rows.get(email) ?? null),
      upsert: (input) => {
        const existing = rows.get(input.email);
        const user: User = { id: existing?.id ?? `id-${String(rows.size + 1)}`, ...input };
        rows.set(input.email, user);
        return Promise.resolve(user);
      },
    };
  }

  const hasher: PasswordHasher = {
    hash: (password) => Promise.resolve(`hashed(${password})`),
    verify: () => Promise.resolve(false),
  };

  it('upserts one hashed user per account and is idempotent', async () => {
    const repository = fakeRepository();
    const accounts = readSeedAccounts(GOOD);

    await seedUsers(accounts, repository, hasher);
    const firstIds = [...repository.rows.values()].map((u) => u.id);
    await seedUsers(
      readSeedAccounts({ ...GOOD, SEED_ADMIN_PASSWORD: 'rotated-admin-pw' }),
      repository,
      hasher,
    );

    expect(repository.rows.size).toBe(5);
    expect([...repository.rows.values()].map((u) => u.id)).toEqual(firstIds);
    expect(repository.rows.get('admin@robofleet.local')).toMatchObject({
      role: 'ADMIN',
      passwordHash: 'hashed(rotated-admin-pw)',
    });
  });
});
