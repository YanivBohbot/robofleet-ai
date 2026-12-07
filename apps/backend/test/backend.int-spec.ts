// Black-box integration test: the BUILT backend (dist/main.js, as `pnpm start` runs it) against real
// PostgreSQL and Redis containers, same images as infrastructure/compose. Needs Docker.
// `pnpm --filter @robofleet/backend test:int` builds first.
import { spawn, type ChildProcess } from 'node:child_process';
import { once } from 'node:events';
import { createServer } from 'node:net';
import { join } from 'node:path';
import { createInterface } from 'node:readline';

import { PostgreSqlContainer, type StartedPostgreSqlContainer } from '@testcontainers/postgresql';
import { RedisContainer, type StartedRedisContainer } from '@testcontainers/redis';

const MAIN = join(__dirname, '..', 'dist', 'main.js');
const REDIS_PASSWORD = 'int-test-redis-pw';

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

  beforeAll(async () => {
    [postgres, redis] = await Promise.all([
      new PostgreSqlContainer('postgres:18.7-alpine').start(),
      new RedisContainer('redis:8.12.0-alpine').withPassword(REDIS_PASSWORD).start(),
    ]);
    backend = await startBackend({
      DATABASE_URL: `postgresql://${postgres.getUsername()}:${postgres.getPassword()}@${ipv4(postgres.getHost())}:${String(postgres.getPort())}/${postgres.getDatabase()}`,
      REDIS_URL: `redis://${ipv4(redis.getHost())}:${String(redis.getPort())}`,
      REDIS_PASSWORD,
    });
  });

  afterAll(async () => {
    await stopBackend(backend.child);
    await Promise.all([postgres.stop(), redis.stop().catch(() => undefined)]);
  });

  it('is ready when PostgreSQL and Redis answer', async () => {
    const res = await fetch(`${backend.baseUrl}/health/ready`);

    expect(res.status).toBe(200);
    expect(await res.json()).toMatchObject({
      status: 'ok',
      details: { postgres: { status: 'up' }, redis: { status: 'up' } },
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
      env: { ...baseEnv(), REDIS_URL: 'redis://127.0.0.1:6379', REDIS_PASSWORD: 'never-printed' },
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
    expect(stderr).not.toContain('never-printed');
  });
});
