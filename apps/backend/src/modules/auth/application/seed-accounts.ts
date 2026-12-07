import { ROLES, type Role } from '../../../common/auth/roles';
import type { PasswordHasher, UserRepository } from './ports';

/** Same bounds as the login DTO (openapi: password 8..256), raised to 12 for seeded accounts. */
export const SEED_PASSWORD_MIN_LENGTH = 12;
export const SEED_PASSWORD_MAX_LENGTH = 256;

/**
 * SEED_*_PASSWORD values published in this repository (.env.example). The seed emails are public
 * too, and a re-run overwrites existing hashes, so seeding them into any database but a local
 * development one would set a public password on a real account (ADMIN included). They are refused
 * unless NODE_ENV is explicitly `development`, as for JWT_SECRET.
 */
export const KNOWN_EXAMPLE_SEED_PASSWORDS: readonly string[] = [
  'dev-only-admin-pw',
  'dev-only-operator-pw',
  'dev-only-robotics-pw',
  'dev-only-maintenance-pw',
  'dev-only-observer-pw',
];

export interface SeedAccount {
  email: string;
  role: Role;
  password: string;
}

/** `FLEET_OPERATOR` → `fleet-operator@robofleet.local`. */
function seedEmail(role: Role): string {
  return `${role.toLowerCase().replaceAll('_', '-')}@robofleet.local`;
}

/** `FLEET_OPERATOR` → `SEED_FLEET_OPERATOR_PASSWORD`. */
export function seedPasswordVariable(role: Role): string {
  return `SEED_${role}_PASSWORD`;
}

/** The seed configuration is unusable. The message names variables and rules, never values. */
export class InvalidSeedConfigError extends Error {
  constructor(readonly problems: readonly string[]) {
    super(`Refusing to seed users:\n  - ${problems.join('\n  - ')}`);
    this.name = 'InvalidSeedConfigError';
  }
}

/**
 * One development account per role, with the password taken from `SEED_<ROLE>_PASSWORD`. Every
 * password is required: there is no code default. The published `.env.example` values are refused
 * unless `NODE_ENV` is explicitly `development` (an unset NODE_ENV does not count: fail closed).
 */
export function readSeedAccounts(env: Record<string, string | undefined>): SeedAccount[] {
  const allowExamples = env.NODE_ENV === 'development';
  const problems: string[] = [];
  const accounts: SeedAccount[] = [];
  for (const role of ROLES) {
    const variable = seedPasswordVariable(role);
    const password = env[variable];
    if (password === undefined || password === '') {
      problems.push(`${variable} is missing`);
    } else if (password.length < SEED_PASSWORD_MIN_LENGTH) {
      problems.push(`${variable} must be at least ${String(SEED_PASSWORD_MIN_LENGTH)} characters`);
    } else if (password.length > SEED_PASSWORD_MAX_LENGTH) {
      problems.push(`${variable} must be at most ${String(SEED_PASSWORD_MAX_LENGTH)} characters`);
    } else if (!allowExamples && KNOWN_EXAMPLE_SEED_PASSWORDS.includes(password)) {
      problems.push(
        `${variable} is a published example value: set your own password outside development`,
      );
    } else {
      accounts.push({ email: seedEmail(role), role, password });
    }
  }
  if (problems.length > 0) {
    throw new InvalidSeedConfigError(problems);
  }
  return accounts;
}

/** Creates or updates each account. Idempotent: keyed by email, a re-run only replaces the hash. */
export async function seedUsers(
  accounts: readonly SeedAccount[],
  users: UserRepository,
  hasher: PasswordHasher,
): Promise<void> {
  for (const account of accounts) {
    await users.upsert({
      email: account.email,
      role: account.role,
      passwordHash: await hasher.hash(account.password),
    });
  }
}
