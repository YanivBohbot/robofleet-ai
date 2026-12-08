// Black-box integration test: the BUILT backend (dist/main.js, as `pnpm start` runs it) against real
// PostgreSQL and Redis containers, same images as infrastructure/compose. Needs Docker.
// `pnpm --filter @robofleet/backend test:int` builds first. Before the backend starts, the suite
// applies the committed migrations (`prisma migrate deploy`) and runs the seed, as an operator would.
// The robot registry is tested over HTTP (login as the seeded users, then /api/v1/robots), and its
// Prisma repository adapter directly, for the unique-violation mapping that races depend on.
import { spawn, type ChildProcess } from 'node:child_process';
import { createHmac, randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:net';
import { dirname, join } from 'node:path';
import { createInterface } from 'node:readline';

import { PostgreSqlContainer, type StartedPostgreSqlContainer } from '@testcontainers/postgresql';
import { RedisContainer, type StartedRedisContainer } from '@testcontainers/redis';
import { Client } from 'pg';

import { createPrismaClient } from '../src/infrastructure/prisma/prisma.module';
import { PrismaRobotRepository } from '../src/modules/fleet/adapters/prisma-robot.repository';
import type { Robot } from '../src/modules/fleet/domain/robot';

const APP_ROOT = join(__dirname, '..');
const MAIN = join(APP_ROOT, 'dist', 'main.js');
const SEED = join(APP_ROOT, 'dist', 'seed.js');
// The CLI's entry point, run with this Node: no npx/pnpm shim (a .cmd on Windows needs a shell).
const PRISMA_CLI = join(dirname(require.resolve('prisma/package.json')), 'build', 'index.js');
const REDIS_PASSWORD = 'int-test-redis-pw';
// Random per run: NODE_ENV=test refuses published example secrets.
const JWT_SECRET = randomBytes(32).toString('hex');
const SEED_PASSWORDS = {
  SEED_ADMIN_PASSWORD: 'int-admin-password',
  SEED_FLEET_OPERATOR_PASSWORD: 'int-operator-password',
  SEED_ROBOTICS_ENGINEER_PASSWORD: 'int-robotics-password',
  SEED_MAINTENANCE_ENGINEER_PASSWORD: 'int-maintenance-password',
  SEED_OBSERVER_PASSWORD: 'int-observer-password',
  SEED_SIMULATOR_PASSWORD: 'int-simulator-password',
};

type LogLine = Record<string, unknown>;

interface RunningBackend {
  child: ChildProcess;
  baseUrl: string;
  logs: LogLine[];
  /** stdout lines that are not JSON, and everything written to stderr. Both must stay empty. */
  stray: string[];
}

/** Containers publish on localhost; the backend's rule is IPv4 127.0.0.1 (see ADR-0013). */
function ipv4(host: string): string {
  return host === 'localhost' ? '127.0.0.1' : host;
}

async function freePort(): Promise<number> {
  const server = createServer();
  server.listen(0, '127.0.0.1');
  await once(server, 'listening');
  const address = server.address();
  server.close();
  if (address === null || typeof address === 'string') {
    throw new Error('no TCP address');
  }
  return address.port;
}

/** Only what the backend needs, plus PATH/SystemRoot so Node can start on every OS. */
function baseEnv(): NodeJS.ProcessEnv {
  const keep = ['PATH', 'Path', 'SystemRoot', 'TEMP', 'TMP', 'HOME', 'USERPROFILE'];
  return Object.fromEntries(keep.filter((k) => k in process.env).map((k) => [k, process.env[k]]));
}

interface Finished {
  code: number | null;
  stdout: string;
  stderr: string;
}

/** Runs a Node script to completion from the app root (where prisma.config.ts lives). */
async function runNode(args: string[], env: NodeJS.ProcessEnv): Promise<Finished> {
  const child = spawn(process.execPath, args, {
    cwd: APP_ROOT,
    env: { ...baseEnv(), ...env },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  let stdout = '';
  let stderr = '';
  child.stdout.on('data', (chunk: Buffer) => (stdout += chunk.toString()));
  child.stderr.on('data', (chunk: Buffer) => (stderr += chunk.toString()));
  const [code] = (await once(child, 'exit')) as [number | null];
  return { code, stdout, stderr };
}

async function runOk(args: string[], env: NodeJS.ProcessEnv): Promise<Finished> {
  const result = await runNode(args, env);
  if (result.code !== 0) {
    throw new Error(`${args.join(' ')} exited with ${String(result.code)}: ${result.stderr}`);
  }
  return result;
}

/**
 * Waits until PostgreSQL answers `SELECT 1` from the host. The container reports ready before the
 * published port always accepts connections (seen once on Docker Desktop for Windows: P1001 from
 * `prisma migrate deploy`, which does not retry).
 */
async function waitForPostgres(connectionString: string): Promise<void> {
  const deadline = Date.now() + 20_000;
  for (;;) {
    const client = new Client({ connectionString, connectionTimeoutMillis: 2_000 });
    try {
      await client.connect();
      await client.query('SELECT 1');
      return;
    } catch (error) {
      if (Date.now() > deadline) {
        throw error;
      }
      await new Promise((resolve) => setTimeout(resolve, 250));
    } finally {
      await client.end().catch(() => undefined);
    }
  }
}

async function startBackend(env: NodeJS.ProcessEnv): Promise<RunningBackend> {
  const port = await freePort();
  const child = spawn(process.execPath, [MAIN], {
    env: { ...baseEnv(), ...env, BACKEND_PORT: String(port), NODE_ENV: 'test' },
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  const logs: LogLine[] = [];
  const stray: string[] = [];
  const stdout = child.stdout;
  // Reading stderr also keeps its pipe from filling up and blocking the child.
  child.stderr.on('data', (chunk: Buffer) => stray.push(`stderr: ${chunk.toString()}`));
  const listening = new Promise<void>((resolve, reject) => {
    const timer = setTimeout(() => {
      reject(new Error(`backend did not start: ${JSON.stringify(logs)}`));
    }, 30_000);
    createInterface({ input: stdout }).on('line', (text) => {
      let line: LogLine;
      try {
        line = JSON.parse(text) as LogLine;
      } catch {
        stray.push(`stdout: ${text}`);
        return;
      }
      logs.push(line);
      if (typeof line.msg === 'string' && line.msg.startsWith('Listening on')) {
        clearTimeout(timer);
        resolve();
      }
    });
    child.once('exit', (code) => {
      clearTimeout(timer);
      reject(new Error(`backend exited with ${String(code)} before listening`));
    });
  });
  await listening;
  return { child, baseUrl: `http://127.0.0.1:${String(port)}`, logs, stray };
}

/** Log lines arrive through a pipe, a moment after the HTTP response: poll for the expected one. */
async function waitForLog(logs: LogLine[], match: (l: LogLine) => boolean): Promise<LogLine> {
  const deadline = Date.now() + 5_000;
  for (;;) {
    const found = logs.find(match);
    if (found !== undefined) {
      return found;
    }
    if (Date.now() > deadline) {
      throw new Error(`log line not found in ${JSON.stringify(logs)}`);
    }
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
}

async function stopBackend(child: ChildProcess): Promise<void> {
  if (child.exitCode !== null || child.signalCode !== null) {
    return;
  }
  const exited = once(child, 'exit');
  child.kill('SIGTERM');
  await exited;
}

describe('backend against real PostgreSQL and Redis (Testcontainers)', () => {
  let postgres: StartedPostgreSqlContainer;
  let redis: StartedRedisContainer;
  let backend: RunningBackend;
  let databaseUrl: string;
  let seedOutput: string;

  beforeAll(async () => {
    [postgres, redis] = await Promise.all([
      new PostgreSqlContainer('postgres:18.7-alpine').start(),
      new RedisContainer('redis:8.12.0-alpine').withPassword(REDIS_PASSWORD).start(),
    ]);
    databaseUrl = `postgresql://${postgres.getUsername()}:${postgres.getPassword()}@${ipv4(postgres.getHost())}:${String(postgres.getPort())}/${postgres.getDatabase()}`;

    await waitForPostgres(databaseUrl);
    await runOk([PRISMA_CLI, 'migrate', 'deploy'], { DATABASE_URL: databaseUrl });
    // Twice: the seed must be idempotent.
    await runOk([SEED], { DATABASE_URL: databaseUrl, ...SEED_PASSWORDS });
    seedOutput = (await runOk([SEED], { DATABASE_URL: databaseUrl, ...SEED_PASSWORDS })).stdout;

    backend = await startBackend({
      DATABASE_URL: databaseUrl,
      REDIS_URL: `redis://${ipv4(redis.getHost())}:${String(redis.getPort())}`,
      REDIS_PASSWORD,
      JWT_SECRET,
    });
  });

  afterAll(async () => {
    await stopBackend(backend.child);
    await Promise.all([postgres.stop(), redis.stop().catch(() => undefined)]);
  });

  it('is ready when PostgreSQL and Redis answer', async () => {
    // The Redis client connects in the background after "Listening on" (RedisModule), so readiness
    // may honestly answer 503 for a moment right after boot. Poll like an orchestrator would.
    const deadline = Date.now() + 10_000;
    let res = await fetch(`${backend.baseUrl}/health/ready`);
    while (res.status !== 200 && Date.now() < deadline) {
      await new Promise((resolve) => setTimeout(resolve, 200));
      res = await fetch(`${backend.baseUrl}/health/ready`);
    }

    const body: unknown = await res.json();
    expect({ status: res.status, body }).toMatchObject({ status: 200 });
    expect(body).toMatchObject({
      status: 'ok',
      details: { postgres: { status: 'up' }, redis: { status: 'up' } },
    });
  });

  describe('schemas (identity, fleet) and seed', () => {
    it('matches prisma/schema.prisma after the committed migrations (no drift)', async () => {
      const diff = await runNode(
        [
          PRISMA_CLI,
          'migrate',
          'diff',
          '--from-config-datasource',
          '--to-schema',
          'prisma/schema.prisma',
          '--exit-code',
        ],
        { DATABASE_URL: databaseUrl },
      );

      // --exit-code: 0 = no difference, 2 = the database and the schema differ (summary on stdout).
      expect({ code: diff.code, diff: diff.stdout.trim() }).toEqual({
        code: 0,
        diff: 'No difference detected.',
      });
    });

    it('seeded one user per role plus the simulator account, idempotently, with argon2id hashes', async () => {
      const client = new Client({ connectionString: databaseUrl });
      await client.connect();
      try {
        const { rows } = await client.query<{ email: string; role: string; password_hash: string }>(
          // role is an enum (declaration order); email breaks the tie between the two ADMINs.
          'SELECT email, role, password_hash FROM identity.users ORDER BY role, email',
        );
        expect(rows.map((r) => [r.email, r.role])).toEqual([
          ['admin@robofleet.local', 'ADMIN'],
          ['simulator@robofleet.local', 'ADMIN'],
          ['fleet-operator@robofleet.local', 'FLEET_OPERATOR'],
          ['robotics-engineer@robofleet.local', 'ROBOTICS_ENGINEER'],
          ['maintenance-engineer@robofleet.local', 'MAINTENANCE_ENGINEER'],
          ['observer@robofleet.local', 'OBSERVER'],
        ]);
        for (const row of rows) {
          expect(row.password_hash).toMatch(/^\$argon2id\$v=19\$m=19456,t=2,p=1\$/);
        }
      } finally {
        await client.end();
      }
      // The seed reports users and roles, never a password.
      expect(seedOutput).toContain('Seeded 6 users');
      for (const password of Object.values(SEED_PASSWORDS)) {
        expect(seedOutput).not.toContain(password);
      }
    });

    it('the seed refuses to run without every password, naming the variables only', async () => {
      const result = await runNode([SEED], {
        DATABASE_URL: databaseUrl,
        ...SEED_PASSWORDS,
        SEED_OBSERVER_PASSWORD: undefined,
        SEED_SIMULATOR_PASSWORD: undefined,
        SEED_ADMIN_PASSWORD: 'too-short',
      });

      expect(result.code).toBe(1);
      expect(result.stdout).toBe('');
      expect(result.stderr).toContain('SEED_OBSERVER_PASSWORD is missing');
      expect(result.stderr).toContain('SEED_SIMULATOR_PASSWORD is missing');
      expect(result.stderr).toContain('SEED_ADMIN_PASSWORD must be at least 12 characters');
      expect(result.stderr).not.toContain('too-short');
    });
  });

  describe('login against the seeded users', () => {
    const post = (path: string, body: unknown) =>
      fetch(`${backend.baseUrl}${path}`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify(body),
      });

    it('returns an HS256 JWT signed with JWT_SECRET for a seeded user', async () => {
      const res = await post('/api/v1/auth/login', {
        email: 'Fleet-Operator@robofleet.local',
        password: SEED_PASSWORDS.SEED_FLEET_OPERATOR_PASSWORD,
      });

      expect(res.status).toBe(200);
      const body = (await res.json()) as Record<string, unknown>;
      expect(body).toMatchObject({
        token_type: 'Bearer',
        expires_in_s: 900,
        role: 'FLEET_OPERATOR',
      });

      // Check the token itself against this run's secret (the robot registry tests below use
      // login tokens on protected routes).
      const [header = '', payload = '', signature = ''] = String(body.access_token).split('.');
      const expected = createHmac('sha256', JWT_SECRET)
        .update(`${header}.${payload}`)
        .digest('base64url');
      expect(signature).toBe(expected);
      expect(JSON.parse(Buffer.from(header, 'base64url').toString())).toMatchObject({
        alg: 'HS256',
      });
      const claims = JSON.parse(Buffer.from(payload, 'base64url').toString()) as Record<
        string,
        unknown
      >;
      expect(claims).toMatchObject({
        role: 'FLEET_OPERATOR',
        iss: 'robofleet-backend',
        aud: 'robofleet-api',
      });
      expect(claims.sub).toMatch(/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/);
    });

    it('answers a wrong password with 401 problem details', async () => {
      const res = await post('/api/v1/auth/login', {
        email: 'observer@robofleet.local',
        password: 'not-the-password',
      });

      expect(res.status).toBe(401);
      expect(res.headers.get('content-type')).toMatch(/^application\/problem\+json/);
    });
  });

  describe('robot registry', () => {
    const SIM_ROBOT = { model: 'sim-amr-v1', site_id: 'warehouse-1', capabilities: ['navigate'] };
    const SIM_SERIALS = [1, 2, 3, 4, 5].map((n) => `SIM-AMR-000${String(n)}`);
    // The login throttle (5 per minute per IP) spans this file: log in once per account, here.
    // Budget: 2 logins above + admin, observer and simulator here = 5 of 5. Do not add a sixth.
    let admin = '';
    let observer = '';
    let simulator = '';

    async function tokenOf(email: string, password: string): Promise<string> {
      const res = await fetch(`${backend.baseUrl}/api/v1/auth/login`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ email, password }),
      });
      expect(res.status).toBe(200);
      return String(((await res.json()) as Record<string, unknown>).access_token);
    }

    function call(method: 'GET' | 'POST', path: string, token: string, body?: unknown) {
      return fetch(`${backend.baseUrl}/api/v1${path}`, {
        method,
        headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
    }

    const ids = (body: unknown) =>
      (body as { items: { robot_id: string }[] }).items.map((r) => r.robot_id);

    beforeAll(async () => {
      admin = await tokenOf('admin@robofleet.local', SEED_PASSWORDS.SEED_ADMIN_PASSWORD);
      observer = await tokenOf('observer@robofleet.local', SEED_PASSWORDS.SEED_OBSERVER_PASSWORD);
      simulator = await tokenOf(
        'simulator@robofleet.local',
        SEED_PASSWORDS.SEED_SIMULATOR_PASSWORD,
      );
    });

    it('lets the simulator service account register its 5 robots (rbt-sim-amr-000N)', async () => {
      for (const serial of SIM_SERIALS) {
        const res = await call('POST', '/robots', simulator, {
          ...SIM_ROBOT,
          serial_number: serial,
        });
        const robotId = `rbt-${serial.toLowerCase()}`;

        expect(res.status).toBe(201);
        expect(res.headers.get('location')).toBe(`/api/v1/robots/${robotId}`);
        expect(await res.json()).toMatchObject({
          robot_id: robotId,
          serial_number: serial,
          lifecycle_state: 'ACTIVE',
          firmware_version: null,
          software_version: null,
          capabilities: ['navigate'],
        });
      }
      expect(SIM_SERIALS.map((s) => `rbt-${s.toLowerCase()}`)).toEqual([
        'rbt-sim-amr-0001',
        'rbt-sim-amr-0002',
        'rbt-sim-amr-0003',
        'rbt-sim-amr-0004',
        'rbt-sim-amr-0005',
      ]);
    });

    it('answers a re-registration with 200 and the stored robot (same registered_at)', async () => {
      const stored = await (await call('GET', '/robots/rbt-sim-amr-0001', admin)).json();

      const res = await call('POST', '/robots', admin, {
        ...SIM_ROBOT,
        serial_number: 'SIM-AMR-0001',
      });

      expect(res.status).toBe(200);
      expect(await res.json()).toEqual(stored);
    });

    it('answers a conflicting re-registration (case-variant serial) with 409 problem details', async () => {
      const res = await call('POST', '/robots', admin, {
        ...SIM_ROBOT,
        serial_number: 'sim-amr-0001',
      });

      expect(res.status).toBe(409);
      expect(res.headers.get('content-type')).toMatch(/^application\/problem\+json/);
      expect(await res.json()).toMatchObject({ errors: [{ field: 'serial_number' }] });
    });

    it('answers two concurrent registrations of a new serial with one 201 and one 200, never 500', async () => {
      // Several serials at once, two requests each, to give the insert race a real chance.
      const serials = [1, 2, 3, 4, 5].map((n) => `RACE-${String(n)}`);
      const responses = await Promise.all(
        serials.flatMap((serial) =>
          [0, 1].map(() =>
            call('POST', '/robots', admin, {
              ...SIM_ROBOT,
              site_id: 'race-site',
              serial_number: serial,
            }),
          ),
        ),
      );

      const statuses = responses.map((r) => r.status);
      for (let i = 0; i < serials.length; i += 1) {
        expect([statuses[2 * i], statuses[2 * i + 1]].sort()).toEqual([200, 201]);
      }
      const listed = await call('GET', '/robots?site_id=race-site', admin);
      expect(ids(await listed.json())).toEqual(serials.map((s) => `rbt-${s.toLowerCase()}`));
    });

    it('lists in keyset pages chained through next_cursor', async () => {
      const seen: string[] = [];
      let cursor: string | null = null;
      let pages = 0;
      do {
        const query: string = `?site_id=warehouse-1&limit=2${cursor === null ? '' : `&cursor=${cursor}`}`;
        const res = await call('GET', `/robots${query}`, observer);
        expect(res.status).toBe(200);
        const body = (await res.json()) as { next_cursor: string | null };
        seen.push(...ids(body));
        cursor = body.next_cursor;
        pages += 1;
      } while (cursor !== null && pages < 10);

      expect(pages).toBe(3);
      expect(seen).toEqual(SIM_SERIALS.map((s) => `rbt-${s.toLowerCase()}`));
    });

    it('answers NUL or control characters in filters and body with 400, never 500', async () => {
      // PostgreSQL rejects NUL in text: unvalidated, these would reach the driver and end in a 500.
      for (const query of ['site_id=%00', 'model=%00', 'site_id=warehouse%0A1']) {
        const res = await call('GET', `/robots?${query}`, observer);
        expect({ query, status: res.status }).toEqual({ query, status: 400 });
      }
      const res = await call('POST', '/robots', admin, {
        ...SIM_ROBOT,
        serial_number: 'NUL-1',
        model: 'sim\u0000amr',
      });
      expect(res.status).toBe(400);
      expect((await call('GET', '/robots/rbt-nul-1', admin)).status).toBe(404);
    });

    it('lets an OBSERVER read (200) but not register (403); an unknown robot is 404', async () => {
      expect((await call('GET', '/robots/rbt-sim-amr-0003', observer)).status).toBe(200);
      expect((await call('GET', '/robots/rbt-sim-amr-9999', observer)).status).toBe(404);

      const res = await call('POST', '/robots', observer, { ...SIM_ROBOT, serial_number: 'OBS-1' });

      expect(res.status).toBe(403);
      expect((await call('GET', '/robots/rbt-obs-1', admin)).status).toBe(404);
    });

    it('stores capabilities as the fleet.Capability enum array', async () => {
      const client = new Client({ connectionString: databaseUrl });
      await client.connect();
      try {
        const { rows } = await client.query<{ type: string }>(
          `SELECT format_type(atttypid, atttypmod) AS type FROM pg_attribute
           WHERE attrelid = 'fleet.robots'::regclass AND attname = 'capabilities'`,
        );
        expect(rows).toEqual([{ type: 'fleet."Capability"[]' }]);
      } finally {
        await client.end();
      }
    });

    describe('Prisma repository adapter (unique violation under @prisma/adapter-pg)', () => {
      const robot = (serial: string): Robot => ({
        robotId: `rbt-${serial.toLowerCase()}`,
        serialNumber: serial,
        model: 'sim-amr-v1',
        siteId: 'adapter-site',
        capabilities: [],
        firmwareVersion: null,
        softwareVersion: null,
        lifecycleState: 'ACTIVE',
        registeredAt: new Date('2026-12-07T10:00:00.000Z'),
      });

      it.each([
        ['the same serial (primary key and unique serial)', 'ADAPTER-1', 'ADAPTER-1'],
        ['a case-variant serial (primary key only)', 'ADAPTER-2', 'adapter-2'],
      ])(
        'rejects a second insert with %s as RobotAlreadyExistsError',
        async (_case, first, second) => {
          const prisma = createPrismaClient(databaseUrl);
          try {
            const repository = new PrismaRobotRepository(prisma);
            await repository.create(robot(first));

            const attempt = repository.create(robot(second));

            await expect(attempt).rejects.toMatchObject({
              name: 'RobotAlreadyExistsError',
              robotId: robot(second).robotId,
            });
          } finally {
            await prisma.$disconnect();
          }
        },
      );
    });
  });

  it('writes only JSON lines, and request lines carry the correlation id', async () => {
    const res = await fetch(`${backend.baseUrl}/api/v1/unknown`, {
      headers: { 'x-correlation-id': 'int-corr-1' },
    });

    expect(res.status).toBe(404);
    expect(res.headers.get('content-type')).toMatch(/^application\/problem\+json/);
    expect(res.headers.get('x-correlation-id')).toBe('int-corr-1');
    const completed = await waitForLog(
      backend.logs,
      (l) => l.msg === 'request completed' && l.correlation_id === 'int-corr-1',
    );
    expect(completed).toMatchObject({ res: { statusCode: 404 } });
  });

  it('stays alive and reports Redis down (503) when Redis goes away', async () => {
    await redis.stop();

    const res = await fetch(`${backend.baseUrl}/health/ready`);

    expect(res.status).toBe(503);
    expect(await res.json()).toMatchObject({
      status: 503,
      checks: { postgres: { status: 'up' }, redis: { status: 'down' } },
    });
    expect((await fetch(`${backend.baseUrl}/health/live`)).status).toBe(200);
    expect(backend.child.exitCode).toBeNull();
    // The cause is in the logs (JSON, with the request's correlation id), not in the response.
    await waitForLog(backend.logs, (l) => String(l.msg).includes('Redis readiness check failed'));
  });

  it('wrote nothing but JSON lines on stdout and nothing on stderr', () => {
    expect(backend.stray).toEqual([]);
  });

  // On Windows, kill('SIGTERM') terminates the process without running handlers.
  (process.platform === 'win32' ? it.skip : it)(
    'shuts down on SIGTERM, even while Redis is unreachable',
    async () => {
      const exited = once(backend.child, 'exit');
      backend.child.kill('SIGTERM');
      const started = Date.now();
      // Nest closes the app (onApplicationShutdown hooks), then re-raises the signal.
      const [, signal] = (await exited) as [number | null, NodeJS.Signals | null];
      expect(signal).toBe('SIGTERM');
      expect(Date.now() - started).toBeLessThan(10_000);
    },
  );
});

describe('backend startup without required configuration', () => {
  it('exits with code 1 and one JSON line that names the variable but no secret', async () => {
    const child = spawn(process.execPath, [MAIN], {
      env: {
        ...baseEnv(),
        REDIS_URL: 'redis://127.0.0.1:6379',
        REDIS_PASSWORD: 'never-printed',
        JWT_SECRET: 'short-and-never-printed',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
    let stderr = '';
    let stdout = '';
    child.stderr.on('data', (chunk: Buffer) => (stderr += chunk.toString()));
    child.stdout.on('data', (chunk: Buffer) => (stdout += chunk.toString()));

    const [code] = (await once(child, 'exit')) as [number | null];

    expect(code).toBe(1);
    expect(stdout).toBe('');
    const lines = stderr.trim().split('\n');
    expect(lines).toHaveLength(1);
    const line = JSON.parse(lines[0] ?? '') as LogLine;
    expect(line).toMatchObject({ level: 'fatal', msg: 'Startup failed' });
    expect(line.error).toContain('DATABASE_URL');
    expect(line.error).toContain('JWT_SECRET');
    expect(stderr).not.toContain('never-printed');
  });
});
