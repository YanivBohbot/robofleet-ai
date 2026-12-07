// Prisma CLI configuration (ADR-0014 §3). Read by `prisma generate` and `prisma migrate`, never by the
// app: it sits outside `src`, so the build (tsconfig.build.json) does not compile it. A compiled
// prisma.config.js next to this file would take precedence and break `prisma generate`.
import { existsSync } from 'node:fs';
import { join } from 'node:path';

import { defineConfig } from 'prisma/config';

// Prisma 7 no longer loads .env files. Read the root .env (as `pnpm start` does) only when the caller
// did not set DATABASE_URL itself, so an explicit value (CI, the integration tests) always wins.
const ROOT_ENV_FILE = join(__dirname, '..', '..', '.env');
if (process.env.DATABASE_URL === undefined && existsSync(ROOT_ENV_FILE)) {
  process.loadEnvFile(ROOT_ENV_FILE);
}

// Not `env('DATABASE_URL')`: that helper throws while the file loads, so `prisma generate` (which
// needs no database) would fail in CI, where no DATABASE_URL exists. The Prisma 7 config reference
// recommends `process.env` for this case. Commands that connect (`migrate deploy`) still fail with
// Prisma's own error when the URL is missing.
const url = process.env.DATABASE_URL;

export default defineConfig({
  schema: 'prisma/schema.prisma',
  migrations: { path: 'prisma/migrations' },
  ...(url === undefined ? {} : { datasource: { url } }),
});
