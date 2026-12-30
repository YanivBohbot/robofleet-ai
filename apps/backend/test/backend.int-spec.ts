// Black-box integration test: the BUILT backend (dist/main.js, as `pnpm start` runs it) against real
// PostgreSQL and Redis containers, same images as infrastructure/compose. Needs Docker.
// `pnpm --filter @robofleet/backend test:int` builds first. Before the backend starts, the suite
// applies the committed migrations (`prisma migrate deploy`) and runs the seed, as an operator would.
// The robot registry and GET /api/v1/auth/me are tested over HTTP (login as the seeded users), and
// the Prisma robot repository adapter directly, for the unique-violation mapping races depend on.
import { spawn, type ChildProcess } from 'node:child_process';
import { createHmac, randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { createServer } from 'node:net';
import { dirname, join } from 'node:path';
import { performance } from 'node:perf_hooks';
import { createInterface } from 'node:readline';

import { PostgreSqlContainer, type StartedPostgreSqlContainer } from '@testcontainers/postgresql';
import { RedisContainer, type StartedRedisContainer } from '@testcontainers/redis';
import { Client } from 'pg';
import { createClient } from 'redis';

import { createPrismaClient } from '../src/infrastructure/prisma/prisma.module';
import { PrismaCommandRepository } from '../src/modules/control/adapters/prisma-command.repository';
import { PrismaRobotRepository } from '../src/modules/fleet/adapters/prisma-robot.repository';
import type { Robot } from '../src/modules/fleet/domain/robot';
import { PrismaMissionRepository } from '../src/modules/mission/adapters/prisma-mission.repository';
import type { Mission } from '../src/modules/mission/domain/mission';
import { RobotClient, eventually } from './fakes/robot-client';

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

async function makeSimulatorAdmin(connectionString: string): Promise<void> {
  const client = new Client({ connectionString });
  await client.connect();
  try {
    const { rowCount } = await client.query(
      "UPDATE identity.users SET role = 'ADMIN' WHERE email = 'simulator@robofleet.local'",
    );
    expect(rowCount).toBe(1);
  } finally {
    await client.end();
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
  /** An OBSERVER token from the registry tests (the login throttle allows 5 logins per minute). */
  let liveToken = '';

  beforeAll(async () => {
    [postgres, redis] = await Promise.all([
      new PostgreSqlContainer('postgres:18.7-alpine').start(),
      new RedisContainer('redis:8.12.2-alpine').withPassword(REDIS_PASSWORD).start(),
    ]);
    databaseUrl = `postgresql://${postgres.getUsername()}:${postgres.getPassword()}@${ipv4(postgres.getHost())}:${String(postgres.getPort())}/${postgres.getDatabase()}`;

    await waitForPostgres(databaseUrl);
    await runOk([PRISMA_CLI, 'migrate', 'deploy'], { DATABASE_URL: databaseUrl });
    // Twice: the seed must be idempotent. In between, the simulator gets the role it had before the
    // SIMULATOR role existed: the second run must narrow it.
    await runOk([SEED], { DATABASE_URL: databaseUrl, ...SEED_PASSWORDS });
    await makeSimulatorAdmin(databaseUrl);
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

  describe('schemas (identity, fleet, control, mission) and seed', () => {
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
          // role is an enum: PostgreSQL sorts it in declaration order.
          'SELECT email, role, password_hash FROM identity.users ORDER BY role',
        );
        expect(rows.map((r) => [r.email, r.role])).toEqual([
          ['admin@robofleet.local', 'ADMIN'],
          ['fleet-operator@robofleet.local', 'FLEET_OPERATOR'],
          ['robotics-engineer@robofleet.local', 'ROBOTICS_ENGINEER'],
          ['maintenance-engineer@robofleet.local', 'MAINTENANCE_ENGINEER'],
          ['observer@robofleet.local', 'OBSERVER'],
          ['simulator@robofleet.local', 'SIMULATOR'],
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
      liveToken = observer;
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

    it('gives the simulator nothing else: 403 on reads, /auth/me and commands', async () => {
      const calls: ['GET' | 'POST', string][] = [
        ['GET', '/robots'],
        ['GET', '/robots/live'],
        ['GET', '/auth/me'],
        ['GET', '/missions'],
        ['POST', '/robots/rbt-sim-amr-0001/emergency-stop'],
        ['POST', '/robots/rbt-sim-amr-0001/manual-control'],
      ];
      for (const [method, path] of calls) {
        const res = await call(method, path, simulator);
        expect({ path, status: res.status }).toEqual({ path, status: 403 });
      }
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

    describe("GET /auth/me (the caller's current role, read from identity.users)", () => {
      /**
       * An HS256 token signed with this run's secret, as the backend issues them, for any `sub`:
       * a valid token for a user that does not exist, without spending the login budget.
       */
      function mintToken(sub: string, role: string): string {
        const encode = (part: object) => Buffer.from(JSON.stringify(part)).toString('base64url');
        const now = Math.floor(Date.now() / 1000);
        const unsigned = `${encode({ alg: 'HS256', typ: 'JWT' })}.${encode({
          role,
          sub,
          iss: 'robofleet-backend',
          aud: 'robofleet-api',
          iat: now,
          exp: now + 300,
        })}`;
        return `${unsigned}.${createHmac('sha256', JWT_SECRET).update(unsigned).digest('base64url')}`;
      }

      async function observerId(client: Client): Promise<string> {
        const { rows } = await client.query<{ id: string }>(
          "SELECT id FROM identity.users WHERE email = 'observer@robofleet.local'",
        );
        return rows[0]?.id ?? '';
      }

      it('answers the seeded OBSERVER with exactly { sub: its users.id, role }', async () => {
        const client = new Client({ connectionString: databaseUrl });
        await client.connect();
        try {
          const res = await call('GET', '/auth/me', observer);

          expect(res.status).toBe(200);
          expect(res.headers.get('cache-control')).toBe('no-store');
          expect(await res.json()).toStrictEqual({
            sub: await observerId(client),
            role: 'OBSERVER',
          });
        } finally {
          await client.end();
        }
      });

      it('reports a role changed in the store after the token was issued', async () => {
        const client = new Client({ connectionString: databaseUrl });
        await client.connect();
        const id = await observerId(client);
        try {
          await client.query(
            "UPDATE identity.users SET role = 'MAINTENANCE_ENGINEER' WHERE id = $1",
            [id],
          );

          // Same token (its claim still says OBSERVER): the answer follows the store.
          const res = await call('GET', '/auth/me', observer);

          expect(res.status).toBe(200);
          expect(await res.json()).toStrictEqual({ sub: id, role: 'MAINTENANCE_ENGINEER' });
        } finally {
          await client.query("UPDATE identity.users SET role = 'OBSERVER' WHERE id = $1", [id]);
          await client.end();
        }
      });

      it.each([
        ['a deleted user (valid token, unknown uuid)', '99999999-9999-4999-8999-999999999999'],
        ['a sub that is not a uuid (never reaches PostgreSQL, so never a 500)', 'not-a-uuid'],
      ])('answers %s with 401 problem details', async (_case, sub) => {
        const res = await call('GET', '/auth/me', mintToken(sub, 'ADMIN'));

        expect(res.status).toBe(401);
        expect(res.headers.get('content-type')).toMatch(/^application\/problem\+json/);
        expect(res.headers.get('www-authenticate')).toBe('Bearer');
      });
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

    describe('robot command channel and emergency stop (the test plays the simulator)', () => {
      const ROBOT_ID = 'rbt-sim-amr-0001';
      let database: Client;
      let robot: RobotClient;

      interface CommandRow {
        type: string;
        result: string;
        reason: string | null;
        requested_by: string;
        answered_at: Date | null;
      }

      const channelUrl = () => `${backend.baseUrl.replace('http', 'ws')}/api/v1/robot-channel`;

      async function rowOf(commandId: string): Promise<CommandRow | undefined> {
        const { rows } = await database.query<CommandRow>(
          `SELECT type, result, reason, requested_by, answered_at
           FROM control.commands WHERE command_id = $1`,
          [commandId],
        );
        return rows[0];
      }

      beforeAll(async () => {
        database = new Client({ connectionString: databaseUrl });
        await database.connect();
        robot = await RobotClient.connect(channelUrl(), simulator);
        robot.answer = { result: 'ACCEPTED', reason: null };
        robot.hello(ROBOT_ID);
        await waitForLog(backend.logs, (l) => String(l.msg).startsWith('Robots connected'));
      });

      afterAll(async () => {
        await robot.disconnect();
        await database.end();
      });

      it('refuses an ADMIN account before the upgrade', async () => {
        const refused = await RobotClient.refused(channelUrl(), {
          authorization: `Bearer ${admin}`,
        });

        expect(refused.status).toBe(403);
      });

      it('stops a robot, and stores who asked and what the robot answered', async () => {
        const res = await call('POST', `/robots/${ROBOT_ID}/emergency-stop`, admin);

        expect(res.status).toBe(200);
        const body = (await res.json()) as { command_id: string; result: string };
        expect(body.result).toBe('ACCEPTED');
        const row = await eventually(async () => {
          const current = await rowOf(body.command_id);
          return current?.result === 'ACCEPTED' ? current : undefined;
        });
        const { rows } = await database.query<{ id: string }>(
          "SELECT id FROM identity.users WHERE email = 'admin@robofleet.local'",
        );
        expect(row).toMatchObject({
          type: 'EMERGENCY_STOP',
          reason: null,
          requested_by: rows[0]?.id,
          answered_at: expect.any(Date) as Date,
        });
      });

      it('stores a refusal with its reason (409)', async () => {
        robot.answer = { result: 'REJECTED', reason: 'unknown_robot' };

        const res = await call('POST', `/robots/${ROBOT_ID}/emergency-stop/reset`, admin);

        robot.answer = { result: 'ACCEPTED', reason: null };
        expect(res.status).toBe(409);
        const commandId = robot.commands.at(-1)?.command_id ?? '';
        expect(await rowOf(commandId)).toMatchObject({
          type: 'RESET_EMERGENCY_STOP',
          result: 'REJECTED',
          reason: 'unknown_robot',
        });
      });

      it('still stops the robot while the database hangs, but refuses the reset', async () => {
        // An exclusive lock makes every write to the table wait, like a database that hangs.
        const blocker = new Client({ connectionString: databaseUrl });
        await blocker.connect();
        await blocker.query('BEGIN');
        await blocker.query('LOCK TABLE control.commands IN ACCESS EXCLUSIVE MODE');
        const sentBefore = robot.commands.length;
        try {
          const stop = await call('POST', `/robots/${ROBOT_ID}/emergency-stop`, admin);
          expect(stop.status).toBe(200);

          const reset = await call('POST', `/robots/${ROBOT_ID}/emergency-stop/reset`, admin);
          expect(reset.status).toBe(503);

          expect(robot.commands.slice(sentBefore).map((c) => c.type)).toEqual(['EMERGENCY_STOP']);
          const missing = await waitForLog(
            backend.logs,
            (l) => l.type === 'EMERGENCY_STOP' && String(l.msg).includes('audit row is missing'),
          );
          expect(missing).toMatchObject({ level: 50, robot_id: ROBOT_ID });
        } finally {
          await blocker.query('ROLLBACK');
          await blocker.end();
        }
      });

      it('never lets a timeout replace an answer, nor another robot answer (Prisma adapter)', async () => {
        const prisma = createPrismaClient(databaseUrl);
        try {
          const repository = new PrismaCommandRepository(prisma);
          const commandId = '0193b0a0-0000-7000-8000-000000000001';
          await repository.create({
            commandId,
            robotId: ROBOT_ID,
            type: 'START_MISSION',
            missionId: '0193b0a0-0000-7000-8000-0000000000aa',
            sessionId: null,
            requestedBy: '11111111-1111-4111-8111-111111111111',
            requestedAt: new Date(),
          });
          const answer = { commandId, reason: null, answeredAt: new Date() } as const;

          await repository.saveNoAnswer(commandId, 'NOT_CONFIRMED');
          await repository.saveAnswer({ ...answer, robotId: 'rbt-other', result: 'REJECTED' });
          expect(await rowOf(commandId)).toMatchObject({ result: 'NOT_CONFIRMED' });

          await repository.saveAnswer({ ...answer, robotId: ROBOT_ID, result: 'ACCEPTED' });
          await repository.saveNoAnswer(commandId, 'NOT_CONFIRMED');
          expect(await rowOf(commandId)).toMatchObject({ result: 'ACCEPTED' });

          const overtakenId = '0193b0a0-0000-7000-8000-000000000002';
          await repository.create({
            commandId: overtakenId,
            robotId: ROBOT_ID,
            type: 'RESET_EMERGENCY_STOP',
            missionId: null,
            sessionId: null,
            requestedBy: '11111111-1111-4111-8111-111111111111',
            requestedAt: new Date(),
          });
          await repository.saveNoAnswer(overtakenId, 'SUPERSEDED');
          expect(await rowOf(overtakenId)).toMatchObject({
            result: 'SUPERSEDED',
            answered_at: null,
          });
        } finally {
          await prisma.$disconnect();
        }
      });

      it('sends the stop to the robot quickly (time from HTTP request to socket)', async () => {
        const delaysMs: number[] = [];
        for (let i = 0; i < 100; i += 1) {
          const startedAtMs = performance.now();
          const res = await call('POST', `/robots/${ROBOT_ID}/emergency-stop`, admin);
          expect(res.status).toBe(200);
          delaysMs.push((robot.arrivalTimesMs.at(-1) ?? Infinity) - startedAtMs);
        }

        delaysMs.sort((a, b) => a - b);
        // Far above the expected value: it only catches a stop that waits for something.
        expect(delaysMs[50]).toBeLessThan(200);
      });
    });

    describe('live robot state (the test plays the telemetry worker, the single writer)', () => {
      // A separate client for the test: the backend itself only reads live:v1:* (ADR-0007 A2).
      let worker: ReturnType<typeof createClient>;
      const SITE_IDS = SIM_SERIALS.map((s) => `rbt-${s.toLowerCase()}`);
      const HASH = {
        connectivity: 'ONLINE',
        operational_status: 'MOVING',
        x_m: '12.4',
        y_m: '3.75',
        yaw_rad: '-1.2e-05',
        battery_percentage: '76.5',
        charging: 'false',
        temperature_c: '41.2',
        last_seen_at: '2026-12-09T09:59:59.250Z',
        last_sequence: '1842',
      };
      /** HASH as a running worker writes it: `updated_at` is its wall clock, now. */
      const freshHash = () => ({ ...HASH, updated_at: new Date().toISOString() });
      type LiveItem = Record<string, unknown> & { robot_id: string; connectivity: string };

      beforeAll(async () => {
        worker = createClient({
          url: `redis://${ipv4(redis.getHost())}:${String(redis.getPort())}`,
          password: REDIS_PASSWORD,
        });
        await worker.connect();
        await worker.hSet('live:v1:robot:rbt-sim-amr-0001', freshHash());
        // A hash for a robot the registry does not know: never returned.
        await worker.hSet('live:v1:robot:rbt-ghost-0001', freshHash());
      });

      // The backend reports ONLINE as STALE when the last write is more than 10 s old.
      beforeEach(() =>
        worker.hSet('live:v1:robot:rbt-sim-amr-0001', 'updated_at', new Date().toISOString()),
      );

      afterAll(() => {
        worker.destroy();
      });

      it('lists every registered robot of the site, UNKNOWN without a hash, never an unregistered one', async () => {
        const res = await call('GET', '/robots/live?site_id=warehouse-1', observer);

        expect(res.status).toBe(200);
        const body = (await res.json()) as { items: LiveItem[]; generated_at: string };
        expect(body.items.map((i) => i.robot_id)).toEqual(SITE_IDS);
        expect(Math.abs(Date.now() - Date.parse(body.generated_at))).toBeLessThan(60_000);
        expect(body.items[0]).toEqual({
          robot_id: 'rbt-sim-amr-0001',
          connectivity: 'ONLINE',
          operational_status: 'MOVING',
          pose: { frame_id: 'map', x_m: 12.4, y_m: 3.75, yaw_rad: -0.000012 },
          battery_percentage: 76.5,
          charging: false,
          temperature_c: 41.2,
          mission_id: null,
          mission_progress_percent: null,
          last_seen_at: '2026-12-09T09:59:59.250Z',
        });
        expect(body.items.slice(1).map((i) => [i.connectivity, i.last_seen_at, i.pose])).toEqual(
          SITE_IDS.slice(1).map(() => ['UNKNOWN', null, null]),
        );
        // Without a filter: every registered robot (other sites too), still no ghost.
        const all = (await (await call('GET', '/robots/live', observer)).json()) as {
          items: LiveItem[];
        };
        expect(all.items.map((i) => i.robot_id)).toEqual(expect.arrayContaining(SITE_IDS));
        expect(all.items.map((i) => i.robot_id)).not.toContain('rbt-ghost-0001');
      });

      it('returns new values after the worker writes again (values change between two calls)', async () => {
        const before = await call('GET', '/robots/rbt-sim-amr-0001/live', observer);
        expect(before.status).toBe(200);
        expect(await before.json()).toMatchObject({
          pose: { x_m: 12.4 },
          battery_percentage: 76.5,
        });

        await worker.hSet('live:v1:robot:rbt-sim-amr-0001', {
          x_m: '13.1',
          battery_percentage: '76.4',
          last_seen_at: '2026-12-09T10:00:00.250Z',
          last_sequence: '1843',
          updated_at: new Date().toISOString(),
        });
        // A faulted sensor: the worker deletes the field, so it becomes unknown (null).
        await worker.hDel('live:v1:robot:rbt-sim-amr-0001', 'temperature_c');

        const after = await call('GET', '/robots/rbt-sim-amr-0001/live', observer);
        expect(await after.json()).toMatchObject({
          pose: { frame_id: 'map', x_m: 13.1, y_m: 3.75 },
          battery_percentage: 76.4,
          temperature_c: null,
          last_seen_at: '2026-12-09T10:00:00.250Z',
        });
      });

      it('answers UNKNOWN for a registered robot without a hash, 404 for an unregistered one, 400 for a bad id', async () => {
        const unknown = await call('GET', '/robots/rbt-sim-amr-0002/live', observer);
        expect(unknown.status).toBe(200);
        expect(await unknown.json()).toMatchObject({
          robot_id: 'rbt-sim-amr-0002',
          connectivity: 'UNKNOWN',
          last_seen_at: null,
        });

        const ghost = await call('GET', '/robots/rbt-ghost-0001/live', observer);
        expect(ghost.status).toBe(404);
        expect(ghost.headers.get('content-type')).toMatch(/^application\/problem\+json/);

        expect((await call('GET', '/robots/RBT-1/live', observer)).status).toBe(400);
        expect((await call('GET', '/robots/live?site_id=%00', observer)).status).toBe(400);
      });

      it('reports an invalid hash or a key of the wrong type as UNKNOWN, logging robot and rules only', async () => {
        await worker.hSet('live:v1:robot:rbt-sim-amr-0004', {
          ...freshHash(),
          charging: 'leaked-value',
        });
        await worker.set('live:v1:robot:rbt-sim-amr-0005', 'not-a-hash');

        const res = await call('GET', '/robots/live?site_id=warehouse-1', observer);

        expect(res.status).toBe(200);
        const body = (await res.json()) as { items: LiveItem[] };
        expect(body.items.map((i) => [i.robot_id, i.connectivity])).toEqual([
          ['rbt-sim-amr-0001', 'ONLINE'],
          ['rbt-sim-amr-0002', 'UNKNOWN'],
          ['rbt-sim-amr-0003', 'UNKNOWN'],
          ['rbt-sim-amr-0004', 'UNKNOWN'],
          ['rbt-sim-amr-0005', 'UNKNOWN'],
        ]);
        const invalid = await waitForLog(backend.logs, (l) => l.robot_id === 'rbt-sim-amr-0004');
        expect(invalid).toMatchObject({ level: 40, problems: ['charging: enum'] });
        expect(typeof invalid.correlation_id).toBe('string');
        const wrongType = await waitForLog(backend.logs, (l) => l.robot_id === 'rbt-sim-amr-0005');
        expect(wrongType).toMatchObject({ level: 40, problems: ['(key): WRONGTYPE'] });
        expect(JSON.stringify(backend.logs)).not.toContain('leaked-value');
      });

      it('reports an ONLINE robot as STALE when nobody has updated it for more than 10 s', async () => {
        await worker.hSet(
          'live:v1:robot:rbt-sim-amr-0001',
          'updated_at',
          new Date(Date.now() - 11_000).toISOString(),
        );

        const res = await call('GET', '/robots/rbt-sim-amr-0001/live', observer);

        expect(await res.json()).toMatchObject({ connectivity: 'STALE' });
        expect(await worker.hGet('live:v1:robot:rbt-sim-amr-0001', 'connectivity')).toBe('ONLINE');
      });

      it('only reads: no write and no MULTI/EXEC reaches Redis while the live routes are served', async () => {
        await worker.configResetStat();

        expect((await call('GET', '/robots/live', observer)).status).toBe(200);
        expect((await call('GET', '/robots/rbt-sim-amr-0001/live', observer)).status).toBe(200);

        const stats = await worker.info('commandstats');
        const commands = [...stats.matchAll(/^cmdstat_([a-z|_-]+):calls=(\d+)/gm)].map(
          ([, name]) => name,
        );
        expect(commands).toContain('hgetall');
        // Only the read commands of the routes, plus what this test sent (CONFIG RESETSTAT, INFO)
        // and possibly a readiness PING.
        expect(
          commands.filter(
            (c) => !['hgetall', 'info', 'config|resetstat', 'ping'].includes(c ?? ''),
          ),
        ).toEqual([]);
      });
    });

    describe('missions', () => {
      const [R2, R3] = ['rbt-sim-amr-0002', 'rbt-sim-amr-0003'] as const;
      let worker: ReturnType<typeof createClient>;
      let database: Client;

      const backendEnv = () => ({
        DATABASE_URL: databaseUrl,
        REDIS_URL: `redis://${ipv4(redis.getHost())}:${String(redis.getPort())}`,
        REDIS_PASSWORD,
        JWT_SECRET,
      });

      function mission(missionId: string, robotId: string): Mission {
        return {
          missionId,
          robotId,
          target: { xM: 30, yM: 20.5 },
          state: 'ASSIGNED',
          failureReason: null,
          requestedBy: '11111111-1111-4111-8111-111111111111',
          createdAt: new Date(),
          startedAt: null,
          endedAt: null,
        };
      }

      /** A simulator that accepts every command, connected and known to this backend. */
      async function connectRobot(to: RunningBackend, robotId: string): Promise<RobotClient> {
        const url = `${to.baseUrl.replace('http', 'ws')}/api/v1/robot-channel`;
        const robot = await RobotClient.connect(url, simulator);
        robot.answer = { result: 'ACCEPTED', reason: null };
        const alreadyLogged = to.logs.length;
        robot.hello(robotId);
        await eventually(() =>
          to.logs.slice(alreadyLogged).find((l) => String(l.msg).startsWith('Robots connected')),
        );
        return robot;
      }

      /** Asks for a mission, just after the worker wrote the robot's live state. */
      async function createMission(on: RunningBackend, robotId: string) {
        await worker.hSet(`live:v1:robot:${robotId}`, {
          connectivity: 'ONLINE',
          operational_status: 'IDLE',
          battery_percentage: '80',
          charging: 'false',
          last_seen_at: '2026-12-28T10:00:00.000Z',
          last_sequence: '1',
          updated_at: new Date().toISOString(),
        });
        return fetch(`${on.baseUrl}/api/v1/missions`, {
          method: 'POST',
          headers: { authorization: `Bearer ${admin}`, 'content-type': 'application/json' },
          body: JSON.stringify({ robot_id: robotId, target: { x_m: 30, y_m: 20.5 } }),
        });
      }

      beforeAll(async () => {
        const env = backendEnv();
        worker = createClient({ url: env.REDIS_URL, password: REDIS_PASSWORD });
        await worker.connect();
        database = new Client({ connectionString: databaseUrl });
        await database.connect();
      });

      afterAll(async () => {
        worker.destroy();
        await database.end();
      });

      it('starts one of two missions requested at once, stores it, and cancels it', async () => {
        const robot = await connectRobot(backend, R2);
        try {
          const responses = await Promise.all([
            createMission(backend, R2),
            createMission(backend, R2),
          ]);

          expect(responses.map((r) => r.status).sort()).toEqual([201, 409]);
          const created = (await responses.find((r) => r.status === 201)?.json()) as {
            mission_id: string;
          };
          expect(created).toMatchObject({ state: 'IN_PROGRESS', target: { x_m: 30, y_m: 20.5 } });
          expect(robot.commands.map((c) => c.type)).toEqual(['START_MISSION']);

          const cancelled = await call('POST', `/missions/${created.mission_id}/cancel`, admin);
          expect(cancelled.status).toBe(200);
          const { rows } = await database.query(
            `SELECT state, version, failure_reason, ended_at IS NOT NULL AS ended
             FROM mission.missions WHERE mission_id = $1`,
            [created.mission_id],
          );
          // ASSIGNED (1), IN_PROGRESS (2), CANCELLED (3).
          expect(rows).toEqual([
            { state: 'CANCELLED', version: 3, failure_reason: null, ended: true },
          ]);
        } finally {
          await robot.disconnect();
        }
      });

      it('closes, from the hello, a mission that ended while the backend restarted', async () => {
        const before = await startBackend(backendEnv());
        let missionId: string;
        try {
          const robot = await connectRobot(before, R3);
          const created = await createMission(before, R3);
          expect(created.status).toBe(201);
          missionId = ((await created.json()) as { mission_id: string }).mission_id;
          // The backend dies, with the connection.
          const closed = robot.closed();
          await stopBackend(before.child);
          await closed;
        } finally {
          await stopBackend(before.child);
        }

        const after = await startBackend(backendEnv());
        try {
          const url = `${after.baseUrl.replace('http', 'ws')}/api/v1/robot-channel`;
          const robot = await RobotClient.connect(url, simulator);
          robot.send('hello', {
            robots: [
              {
                robot_id: R3,
                emergency_stopped: false,
                active_mission_id: null,
                last_mission: { mission_id: missionId, outcome: 'COMPLETED', reason: null },
              },
            ],
          });

          const row = await eventually(async () => {
            const { rows } = await database.query<{ state: string }>(
              'SELECT state FROM mission.missions WHERE mission_id = $1',
              [missionId],
            );
            return rows[0]?.state === 'IN_PROGRESS' ? undefined : rows[0];
          });
          expect(row).toEqual({ state: 'COMPLETED' });
          await robot.disconnect();
        } finally {
          await stopBackend(after.child);
        }
      });

      it('stores who drove a robot by hand, never the orders, and a mission refused meanwhile', async () => {
        const countCommands = async () => {
          const { rows } = await database.query<{ count: string }>(
            'SELECT count(*) FROM control.commands',
          );
          return Number(rows[0]?.count);
        };
        const robot = await connectRobot(backend, R2);
        try {
          const taken = await call('POST', `/robots/${R2}/manual-control`, admin);
          expect(taken.status).toBe(201);
          const { session_id: sessionId } = (await taken.json()) as { session_id: string };
          const manualControl = `/robots/${R2}/manual-control/${sessionId}`;

          const rowsBefore = await countCommands();
          robot.drivingState(R2, sessionId, { last_sequence: 0 });
          for (let sequence = 1; sequence <= 5; sequence += 1) {
            const driven = await call('POST', `${manualControl}/drive`, admin, {
              sequence,
              linear_mps: 0.5,
              angular_radps: 0,
            });
            expect(driven.status).toBe(200);
          }
          await eventually(() => (robot.drives.length === 5 ? true : undefined));
          expect(await countCommands()).toBe(rowsBefore);

          robot.answer = { result: 'REJECTED', reason: 'manual_control_active' };
          expect((await createMission(backend, R2)).status).toBe(409);
          const missions = await database.query(
            `SELECT state, failure_reason FROM mission.missions
             WHERE robot_id = $1 ORDER BY created_at DESC LIMIT 1`,
            [R2],
          );
          expect(missions.rows).toEqual([
            { state: 'FAILED', failure_reason: 'manual_control_active' },
          ]);

          robot.answer = { result: 'ACCEPTED', reason: null };
          expect((await call('POST', `${manualControl}/release`, admin)).status).toBe(200);
          const { rows } = await database.query(
            `SELECT type, result, mission_id FROM control.commands
             WHERE session_id = $1 ORDER BY requested_at`,
            [sessionId],
          );
          expect(rows).toEqual([
            { type: 'START_MANUAL', result: 'ACCEPTED', mission_id: null },
            { type: 'END_MANUAL', result: 'ACCEPTED', mission_id: null },
          ]);
        } finally {
          await robot.disconnect();
        }
      });

      describe('Prisma mission repository', () => {
        const FIRST = '0193b0a0-0000-7000-8000-0000000000a1';
        const SECOND = '0193b0a0-0000-7000-8000-0000000000a2';
        let prisma: ReturnType<typeof createPrismaClient>;
        let repository: PrismaMissionRepository;

        beforeAll(() => {
          prisma = createPrismaClient(databaseUrl);
          repository = new PrismaMissionRepository(prisma);
        });
        beforeEach(() => database.query("DELETE FROM mission.missions WHERE robot_id = 'rbt-db'"));
        afterAll(() => prisma.$disconnect());

        it('refuses a second active mission of a robot, whatever writes it (partial index)', async () => {
          await repository.create(mission(FIRST, 'rbt-db'));

          await expect(repository.create(mission(SECOND, 'rbt-db'))).rejects.toMatchObject({
            name: 'RobotBusyError',
          });
          await expect(
            database.query(
              `INSERT INTO mission.missions
                 (mission_id, robot_id, target_x_m, target_y_m, state, requested_by, created_at)
               VALUES ($1, 'rbt-db', 0, 0, 'IN_PROGRESS', $1, now())`,
              [SECOND],
            ),
          ).rejects.toMatchObject({ constraint: 'missions_one_active_per_robot' });

          await repository.change(FIRST, ['ASSIGNED'], { state: 'FAILED', endedAt: new Date() });
          await repository.create(mission(SECOND, 'rbt-db'));
          expect(await repository.findActive(['rbt-db', R2])).toMatchObject([
            { missionId: SECOND, target: { xM: 30, yM: 20.5 } },
          ]);
        });

        it('lets only one of two concurrent writers end a mission', async () => {
          await repository.create(mission(FIRST, 'rbt-db'));
          const from = ['ASSIGNED', 'IN_PROGRESS'] as const;

          const results = await Promise.all([
            repository.change(FIRST, from, { state: 'COMPLETED', endedAt: new Date() }),
            repository.change(FIRST, from, { state: 'CANCELLED', endedAt: new Date() }),
          ]);

          const winner = results.find((result) => result !== null);
          expect(results.filter((result) => result === null)).toHaveLength(1);
          expect(await repository.find(FIRST)).toEqual(winner);
        });
      });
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
    // The live routes answer 503 problem details, without the driver error.
    const live = await fetch(`${backend.baseUrl}/api/v1/robots/live`, {
      headers: { authorization: `Bearer ${liveToken}` },
    });
    expect(live.status).toBe(503);
    expect(live.headers.get('content-type')).toMatch(/^application\/problem\+json/);
    const problem = (await live.json()) as Record<string, unknown>;
    expect(Object.keys(problem).sort()).toEqual([
      'correlation_id',
      'instance',
      'status',
      'title',
      'type',
    ]);
    await waitForLog(backend.logs, (l) => l.msg === 'Live state store unavailable');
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
