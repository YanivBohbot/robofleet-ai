import { ROLES, type Role } from '../../../common/auth/roles';
import { normalizeEmail } from '../domain/user';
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
  'dev-only-simulator-pw',
];

export interface SeedAccount {
  email: string;
  role: Role;
  password: string;
}

/** An account to seed, before its password is read from `variable`. */
export interface SeedCandidate {
  email: string;
  role: Role;
  variable: string;
}

/**
 * Service accounts: machine clients, seeded next to the per-role accounts. Their email is explicit
 * because their role is not unique (`seedEmail(ADMIN)` is already `admin@robofleet.local`).
 * - The simulator (P1-09) logs in with this account and registers its robots with
 *   `POST /api/v1/robots`, which only ADMIN may call (ADR-0011: a service token for the simulator's
 *   robot registration). ADMIN is broader than registration needs; a narrower role is future work.
 */
export const SERVICE_ACCOUNTS: readonly SeedCandidate[] = [
  { email: 'simulator@robofleet.local', role: 'ADMIN', variable: 'SEED_SIMULATOR_PASSWORD' },
];

/** `FLEET_OPERATOR` → `fleet-operator@robofleet.local`. */
function seedEmail(role: Role): string {
  return `${role.toLowerCase().replaceAll('_', '-')}@robofleet.local`;
}

/** `FLEET_OPERATOR` → `SEED_FLEET_OPERATOR_PASSWORD`. */
export function seedPasswordVariable(role: Role): string {
  return `SEED_${role}_PASSWORD`;
}

/** Every account the seed creates: one per role, then the service accounts. */
export function seedCandidates(): SeedCandidate[] {
  return [
    ...ROLES.map((role) => ({
      email: seedEmail(role),
      role,
      variable: seedPasswordVariable(role),
    })),
    ...SERVICE_ACCOUNTS,
  ];
}

/**
 * Seeding upserts by email, so two candidates with the same (normalized) email would silently
 * become one user with the last one's role and password. One problem per duplicated email; emails
 * are public, so the message names them.
 */
function duplicateEmailProblems(candidates: readonly SeedCandidate[]): string[] {
  const variablesByEmail = new Map<string, string[]>();
  for (const { email, variable } of candidates) {
    const key = normalizeEmail(email);
    variablesByEmail.set(key, [...(variablesByEmail.get(key) ?? []), variable]);
  }
  return [...variablesByEmail]
    .filter(([, variables]) => variables.length > 1)
    .map(
      ([email, variables]) =>
        `${email} is used by more than one seeded account (${variables.join(', ')})`,
    );
}

/** The seed configuration is unusable. The message names variables and rules, never values. */
export class InvalidSeedConfigError extends Error {
  constructor(readonly problems: readonly string[]) {
    super(`Refusing to seed users:\n  - ${problems.join('\n  - ')}`);
    this.name = 'InvalidSeedConfigError';
  }
}

/** The problem with one password variable, or `undefined` if the value is usable. */
function passwordProblem(
  variable: string,
  password: string | undefined,
  allowExamples: boolean,
): string | undefined {
  if (password === undefined || password === '') {
    return `${variable} is missing`;
  }
  if (password.length < SEED_PASSWORD_MIN_LENGTH) {
    return `${variable} must be at least ${String(SEED_PASSWORD_MIN_LENGTH)} characters`;
  }
  if (password.length > SEED_PASSWORD_MAX_LENGTH) {
    return `${variable} must be at most ${String(SEED_PASSWORD_MAX_LENGTH)} characters`;
  }
  if (!allowExamples && KNOWN_EXAMPLE_SEED_PASSWORDS.includes(password)) {
    return `${variable} is a published example value: set your own password outside development`;
  }
  return undefined;
}

/**
 * The accounts to seed:
 * - one development account per role (`<role>@robofleet.local`), password from `SEED_<ROLE>_PASSWORD`;
 * - then each service account of SERVICE_ACCOUNTS (today `simulator@robofleet.local`, ADMIN, password
 *   from `SEED_SIMULATOR_PASSWORD`).
 * Every password is required (there is no code default) and is 12..256 characters. The published
 * `.env.example` values are refused unless `NODE_ENV` is explicitly `development` (an unset NODE_ENV
 * does not count: fail closed). Two accounts with the same email are refused (seeding is keyed by
 * email). All problems are reported at once, naming variables and emails, never passwords.
 * `candidates` is injectable for tests; the seed uses the default.
 */
export function readSeedAccounts(
  env: Record<string, string | undefined>,
  candidates: readonly SeedCandidate[] = seedCandidates(),
): SeedAccount[] {
  const allowExamples = env.NODE_ENV === 'development';
  const problems: string[] = duplicateEmailProblems(candidates);
  const accounts: SeedAccount[] = [];
  for (const { email, role, variable } of candidates) {
    const password = env[variable];
    const problem = passwordProblem(variable, password, allowExamples);
    if (problem !== undefined) {
      problems.push(problem);
    } else if (password !== undefined) {
      accounts.push({ email: normalizeEmail(email), role, password });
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
