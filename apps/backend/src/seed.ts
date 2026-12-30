// Development seed: one user per human role, plus the simulator's service account
// simulator@robofleet.local (SIMULATOR) (`pnpm --filter @robofleet/backend db:seed`).
// Composition root outside Nest: it wires the auth module's own adapters, so the auth module stays
// the only writer of the `identity` schema. Passwords come from SEED_<ROLE>_PASSWORD and
// SEED_SIMULATOR_PASSWORD; nothing is seeded unless all six are set (12+ characters), and the
// published .env.example values are refused unless NODE_ENV=development. Idempotent: keyed by
// email, a re-run updates the hashes.
import { createPrismaClient } from './infrastructure/prisma/prisma.module';
import { Argon2PasswordHasher } from './modules/auth/adapters/argon2-password-hasher';
import { PrismaUserRepository } from './modules/auth/adapters/prisma-user.repository';
import { readSeedAccounts, seedUsers } from './modules/auth/application/seed-accounts';

function writeLine(stream: NodeJS.WriteStream, level: string, fields: Record<string, unknown>) {
  const line = { level, time: new Date().toISOString(), name: 'robofleet-seed', ...fields };
  stream.write(`${JSON.stringify(line)}\n`);
}

async function main(): Promise<void> {
  // Validate everything before touching the database.
  const accounts = readSeedAccounts(process.env);
  const databaseUrl = process.env.DATABASE_URL;
  if (databaseUrl === undefined || databaseUrl === '') {
    throw new Error('DATABASE_URL is missing');
  }

  const prisma = createPrismaClient(databaseUrl);
  try {
    await seedUsers(accounts, new PrismaUserRepository(prisma), new Argon2PasswordHasher());
  } finally {
    await prisma.$disconnect();
  }
  writeLine(process.stdout, 'info', {
    msg: `Seeded ${String(accounts.length)} users`,
    users: accounts.map(({ email, role }) => ({ email, role })),
  });
}

main().catch((error: unknown) => {
  writeLine(process.stderr, 'fatal', {
    msg: 'Seed failed',
    error: error instanceof Error ? error.message : String(error),
  });
  process.exitCode = 1;
});
