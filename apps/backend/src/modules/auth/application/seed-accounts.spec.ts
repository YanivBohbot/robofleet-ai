import { readFileSync } from 'node:fs';
import { join } from 'node:path';

import type { User } from '../domain/user';
import type { PasswordHasher, UserRepository } from './ports';
import {
  InvalidSeedConfigError,
  KNOWN_EXAMPLE_SEED_PASSWORDS,
  readSeedAccounts,
  seedCandidates,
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
  SEED_SIMULATOR_PASSWORD: 'simulator-password-123',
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
  it('returns one account per role, then the simulator service account, with stable emails', () => {
    const accounts = readSeedAccounts(GOOD);

    expect(accounts.map((a) => [a.email, a.role])).toEqual([
      ['admin@robofleet.local', 'ADMIN'],
      ['fleet-operator@robofleet.local', 'FLEET_OPERATOR'],
      ['robotics-engineer@robofleet.local', 'ROBOTICS_ENGINEER'],
      ['maintenance-engineer@robofleet.local', 'MAINTENANCE_ENGINEER'],
      ['observer@robofleet.local', 'OBSERVER'],
      ['simulator@robofleet.local', 'SIMULATOR'],
    ]);
    expect(accounts[0]?.password).toBe('admin-password-123');
  });

  it('gives the simulator its own narrow role, email and password variable', () => {
    const simulator = readSeedAccounts(GOOD).find((a) => a.email === 'simulator@robofleet.local');

    expect(simulator).toEqual({
      email: 'simulator@robofleet.local',
      role: 'SIMULATOR',
      password: 'simulator-password-123',
    });
  });

  it('never gives two accounts the same email (seeding is keyed by email)', () => {
    const emails = readSeedAccounts(GOOD).map((a) => a.email);

    expect(new Set(emails).size).toBe(emails.length);
  });

  it('refuses two accounts with the same email: upsert by email would let the last role win', () => {
    const candidates = [
      ...seedCandidates(),
      { email: ' Admin@RoboFleet.local', role: 'OBSERVER', variable: 'SEED_EXTRA_PASSWORD' },
    ] as const;

    let problems: readonly string[] = [];
    try {
      readSeedAccounts({ ...GOOD, SEED_EXTRA_PASSWORD: 'extra-password-123' }, candidates);
    } catch (error) {
      if (!(error instanceof InvalidSeedConfigError)) {
        throw error;
      }
      problems = error.problems;
    }

    expect(problems).toEqual([
      'admin@robofleet.local is used by more than one seeded account (SEED_ADMIN_PASSWORD, SEED_EXTRA_PASSWORD)',
    ]);
  });

  it('seeds from seedCandidates() by default', () => {
    expect(readSeedAccounts(GOOD).map(({ email, role }) => ({ email, role }))).toEqual(
      seedCandidates().map(({ email, role }) => ({ email, role })),
    );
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

  it('applies the same length rules to SEED_SIMULATOR_PASSWORD', () => {
    expect(problemsOf({ ...GOOD, SEED_SIMULATOR_PASSWORD: 'short-pw-11' })).toEqual([
      'SEED_SIMULATOR_PASSWORD must be at least 12 characters',
    ]);
    expect(problemsOf({ ...GOOD, SEED_SIMULATOR_PASSWORD: 'x'.repeat(257) })).toEqual([
      'SEED_SIMULATOR_PASSWORD must be at most 256 characters',
    ]);
  });

  it('accepts exactly 12 characters', () => {
    expect(() => readSeedAccounts({ ...GOOD, SEED_ADMIN_PASSWORD: '123456789012' })).not.toThrow();
    expect(() =>
      readSeedAccounts({ ...GOOD, SEED_SIMULATOR_PASSWORD: '123456789012' }),
    ).not.toThrow();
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
    expect((error as InvalidSeedConfigError).problems).toHaveLength(6);
    expect(error?.message).not.toContain('hunter2');
  });
});

describe('readSeedAccounts with the published example passwords', () => {
  const examples = exampleSeedPasswords();

  it('.env.example publishes one password per seeded account, all in KNOWN_EXAMPLE_SEED_PASSWORDS', () => {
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

  it('refuses the published simulator password alone outside development', () => {
    const problems = problemsOf({
      ...GOOD,
      SEED_SIMULATOR_PASSWORD: examples.SEED_SIMULATOR_PASSWORD,
      NODE_ENV: 'production',
    });

    expect(problems).toEqual([
      'SEED_SIMULATOR_PASSWORD is a published example value: set your own password outside development',
    ]);
  });

  it('accepts them when NODE_ENV is explicitly development (local dev with the copied .env)', () => {
    const accounts = readSeedAccounts({ ...examples, NODE_ENV: 'development' });

    expect(accounts).toHaveLength(6);
    expect(accounts.find((a) => a.email === 'simulator@robofleet.local')).toMatchObject({
      role: 'SIMULATOR',
      password: 'dev-only-simulator-pw',
    });
  });
});

describe('seedUsers', () => {
  /** In-memory repository keyed by email, like the unique index. */
  function fakeRepository(): UserRepository & { rows: Map<string, User> } {
    const rows = new Map<string, User>();
    return {
      rows,
      findByEmail: (email) => Promise.resolve(rows.get(email) ?? null),
      findById: (id) => Promise.resolve([...rows.values()].find((u) => u.id === id) ?? null),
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

    expect(repository.rows.size).toBe(6);
    expect([...repository.rows.values()].map((u) => u.id)).toEqual(firstIds);
    expect(repository.rows.get('admin@robofleet.local')).toMatchObject({
      role: 'ADMIN',
      passwordHash: 'hashed(rotated-admin-pw)',
    });
    expect(repository.rows.get('simulator@robofleet.local')).toMatchObject({
      role: 'SIMULATOR',
      passwordHash: 'hashed(simulator-password-123)',
    });
  });

  it('narrows a simulator account that an older seed made ADMIN', async () => {
    const repository = fakeRepository();
    const email = 'simulator@robofleet.local';
    const old = await repository.upsert({ email, role: 'ADMIN', passwordHash: 'old' });

    await seedUsers(readSeedAccounts(GOOD), repository, hasher);

    expect(repository.rows.get(email)).toMatchObject({ id: old.id, role: 'SIMULATOR' });
  });
});
