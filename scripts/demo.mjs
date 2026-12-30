// One command that starts the whole RoboFleet AI demo on this machine: `pnpm demo`.
//
// Scope decision of 2026-12-09 (docs/roadmap/implementation-roadmap.md): there are no app images
// yet, so the infrastructure runs in Docker and the apps run on the host, as in development.
//
//   1. setup:  infra up (Kafka, PostgreSQL, Redis, MongoDB), migrations, seed (builds the
//              backend), the telemetry worker's MongoDB history store and writer user
//              (`robofleet-telemetry-worker-db`, Phase 2; required: the worker cannot start
//              without it, so a failure stops the demo), the fleet agent's own schema and read-only role
//              (`robofleet-fleet-agent-db`) and its MongoDB notes and read-only user
//              (`robofleet-fleet-agent-mongo-db`, ADR-0019). When one of these two agent steps
//              fails (variables missing or refused), the demo goes on without the matching tools
//              and says why
//   2. start:  backend and telemetry worker; wait until the worker has consumed the backlog of
//              earlier runs (otherwise it would write old robots and poses back after the reset)
//   3. reset:  delete the Redis `live:v1:*` keys, for a clean slate (no robot or pose left over
//              from an earlier run). Not needed for the restart freeze any more (P2-09, fixed by
//              ADR-0018): each simulator run carries a newer boot epoch, which the worker follows
//              at once even with the keys kept (--keep-live-state)
//   4. start:  AI assistant (the Strands fleet agent, ADR-0017, on 8100), dashboard, simulator
//
// It warns when .env still has secrets published in .env.example (`node scripts/dev-secrets.mjs`
// replaces them), and starts anyway.
//
// Each app writes its logs to .demo-logs/<name>.log; the console only shows status lines.
// The telemetry worker is started again when it exits with an error (it does so on purpose when its
// Kafka client is stuck, see its README): after 5 s, then twice as long each time, up to 60 s. Not
// after exit code 2, a wrong configuration.
// Ctrl+C stops the apps (the infrastructure keeps running: `pnpm infra:down` stops it).
//
// Options: --skip-setup (no infra up, migrate, seed, history store or fleet agent database steps),
//          --keep-live-state (no reset), --no-sim (do not start the simulator),
//          --no-assistant (do not start the AI assistant, and skip its database steps).

import { spawn, spawnSync } from 'node:child_process';
import { createWriteStream, existsSync, mkdirSync, readFileSync } from 'node:fs';
import net from 'node:net';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { publishedSecrets } from './published-secrets.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const LOG_DIR = path.join(ROOT, '.demo-logs');
const IS_WINDOWS = process.platform === 'win32';
const options = new Set(process.argv.slice(2));
for (const option of options) {
  if (
    !['--skip-setup', '--keep-live-state', '--no-sim', '--no-assistant', '--help'].includes(option)
  ) {
    fail(`Unknown option ${option}. Run with --help.`);
  }
}
if (options.has('--help')) {
  console.log(
    readFileSync(fileURLToPath(import.meta.url), 'utf8')
      .split('\n')
      .filter((line) => line.startsWith('//'))
      .map((line) => line.slice(3))
      .join('\n'),
  );
  process.exit(0);
}

const COMPOSE = [
  'compose',
  '--env-file',
  '.env',
  '-f',
  'infrastructure/compose/compose.yaml',
  '--profile',
  'infra',
];
const SCENARIO = 'robotics/python-simulator/scenarios/warehouse-1.yaml';

/** Long-running apps, in start order. `ready` is polled until it answers 2xx. */
const APPS = [
  {
    name: 'backend',
    command: 'pnpm --filter @robofleet/backend start',
    port: 3000,
    ready: 'http://127.0.0.1:3000/health/ready',
  },
  {
    name: 'worker',
    command: 'uv run --env-file .env robofleet-telemetry-worker',
    restart: true,
  },
  {
    // The dashboard proxies /assistant to 8100. The process environment wins over uv's
    // --env-file, so this pins the port even if .env sets another FLEET_AGENT_PORT.
    name: 'fleet-agent',
    command: 'uv run --env-file .env robofleet-fleet-agent',
    env: { FLEET_AGENT_PORT: '8100' },
    port: 8100,
    ready: 'http://127.0.0.1:8100/health',
    skip: options.has('--no-assistant'),
  },
  {
    name: 'dashboard',
    command: 'pnpm --filter @robofleet/frontend dev',
    port: 5173,
    ready: 'http://127.0.0.1:5173/',
  },
  {
    name: 'simulator',
    // 24 simulated hours in real time: long enough for any demo.
    command: `uv run --env-file .env robofleet-sim ${SCENARIO} --sink kafka --duration-s 86400 --real-time-factor 1`,
    skip: options.has('--no-sim'),
  },
];

/** The current process of each app, by name. @type {Map<string, import('node:child_process').ChildProcess>} */
const running = new Map();
let stopping = false;

const RESTART_DELAY_MS = 5_000;
const RESTART_MAX_DELAY_MS = 60_000;
/** An app that ran this long was healthy: its next restart waits RESTART_DELAY_MS again. */
const HEALTHY_AFTER_MS = 120_000;
/** The worker's exit code for a wrong configuration: starting it again cannot help. */
const EXIT_CONFIG = 2;

function log(message) {
  console.log(`[demo] ${message}`);
}

function fail(message) {
  console.error(`[demo] ERROR: ${message}`);
  process.exit(1);
}

/** Runs a setup step to completion, output to its log file. Fails the demo on a non-zero exit. */
function runStep(name, command, args) {
  log(`${name}...`);
  // Windows runs pnpm through its .cmd shim, so through a shell. The arguments are constants of
  // this file, never user input, so joining them into one command line is safe.
  const useShell = IS_WINDOWS && command !== 'docker';
  const result = useShell
    ? spawnSync([command, ...args].join(' '), { cwd: ROOT, encoding: 'utf8', shell: true })
    : spawnSync(command, args, { cwd: ROOT, encoding: 'utf8' });
  const output = `${result.stdout ?? ''}${result.stderr ?? ''}`;
  if (result.status !== 0) {
    console.error(output.split('\n').slice(-15).join('\n'));
    fail(`${name} failed (exit ${String(result.status)}).`);
  }
  return output;
}

/**
 * Runs one of the fleet agent's optional setup commands. Optional: the agent runs without it
 * (the matching tools then answer "not configured" or are not offered), so a failure is reported
 * and the demo goes on. The commands name a missing variable, never a value.
 */
function setupOptional(label, command, missingTools, variables) {
  log(`${label}...`);
  const result = spawnSync(command, { cwd: ROOT, encoding: 'utf8', shell: true });
  if (result.status === 0) {
    log(`${label}: done.`);
    return;
  }
  const errors = `${result.stderr ?? ''}`.trim().split('\n').slice(-5);
  for (const line of errors) {
    log(`  ${line}`);
  }
  log(
    `WARNING: ${command} failed (exit ${String(result.status)}). The assistant starts anyway, ` +
      `without ${missingTools}. Set ${variables} in .env (see .env.example; on a dev machine ` +
      'the published example passwords also need FLEET_AGENT_ALLOW_DEV_SECRETS=true), then ' +
      're-run it.',
  );
}

/**
 * The telemetry worker's MongoDB history store (Phase 2 steps H1 and H2): the time-series
 * collection and the insert-only user the worker logs in as. Required, unlike the fleet agent's
 * steps: the worker writes every batch there before it commits, so it cannot run without it.
 */
function setupTelemetryHistory() {
  const label = "Creating the telemetry worker's history store (MongoDB) and its writer user";
  log(`${label}...`);
  const command = 'uv run --env-file .env robofleet-telemetry-worker-db';
  // A constant command line, never user input (see runStep).
  const result = spawnSync(command, { cwd: ROOT, encoding: 'utf8', shell: true });
  if (result.status !== 0) {
    const output = `${result.stdout ?? ''}${result.stderr ?? ''}`.trim();
    console.error(output.split('\n').slice(-5).join('\n'));
    fail(
      `${label} failed (exit ${String(result.status)}). Set TELEMETRY_MONGO_ADMIN_URL and ` +
        'TELEMETRY_MONGO_WRITER_PASSWORD in .env (see .env.example; on a dev machine the ' +
        'published example passwords also need TELEMETRY_ALLOW_DEV_SECRETS=true), then re-run.',
    );
  }
}

/** The fleet agent's PostgreSQL schema and reader role, then its MongoDB notes and reader user. */
function setupFleetAgentStores() {
  setupOptional(
    "Creating the fleet agent's database schema and read-only role",
    'uv run --env-file .env robofleet-fleet-agent-db',
    'its maintenance-history tool',
    'FLEET_AGENT_DB_ADMIN_URL and FLEET_AGENT_DB_READER_PASSWORD',
  );
  setupOptional(
    "Loading the fleet agent's MongoDB notes and read-only user",
    'uv run --env-file .env robofleet-fleet-agent-mongo-db',
    'its MongoDB tools',
    'FLEET_AGENT_MONGO_ADMIN_URL and FLEET_AGENT_MONGO_READER_PASSWORD',
  );
}

function portInUse(port) {
  return new Promise((resolve) => {
    const socket = net.connect({ host: '127.0.0.1', port });
    socket.once('connect', () => {
      socket.destroy();
      resolve(true);
    });
    socket.once('error', () => {
      resolve(false);
    });
  });
}

/** Sum of the telemetry-ingest consumer group's lag, or null when it cannot be read yet. */
function workerLag() {
  const result = spawnSync(
    'docker',
    [
      ...COMPOSE,
      'exec',
      '-T',
      'kafka',
      '/opt/kafka/bin/kafka-consumer-groups.sh',
      '--bootstrap-server',
      'localhost:9092',
      '--describe',
      '--group',
      'telemetry-ingest',
    ],
    { cwd: ROOT, encoding: 'utf8' },
  );
  if (result.status !== 0) {
    return null;
  }
  const rows = result.stdout
    .split('\n')
    .map((line) => line.trim().split(/\s+/))
    .filter((cells) => cells[0] === 'telemetry-ingest');
  if (rows.length === 0) {
    return null;
  }
  // Columns: GROUP TOPIC PARTITION CURRENT-OFFSET LOG-END-OFFSET LAG ...; '-' = nothing to read.
  return rows.reduce((sum, cells) => sum + (cells[5] === '-' ? 0 : Number(cells[5])), 0);
}

async function waitWorkerCaughtUp(timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    const lag = workerLag();
    if (lag === 0) {
      return true;
    }
    await new Promise((resolve) => setTimeout(resolve, 1_000));
  }
  return false;
}

async function waitReady(url, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  while (Date.now() < deadline) {
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(2_000) });
      if (response.ok) {
        return true;
      }
    } catch {
      // not listening yet
    }
    await new Promise((resolve) => setTimeout(resolve, 500));
  }
  return false;
}

/** Starts an app. `restartDelayMs` is set when it is started again after a failure. */
function start(app, restartDelayMs) {
  const logFile = path.join(LOG_DIR, `${app.name}.log`);
  const out = createWriteStream(logFile, { flags: restartDelayMs === undefined ? 'w' : 'a' });
  const startedAt = Date.now();
  // shell: Windows needs it for pnpm.cmd; detached (POSIX only): its own process group, so
  // stopping it also stops the processes it started.
  const child = spawn(app.command, {
    cwd: ROOT,
    env: { ...process.env, ...app.env },
    shell: true,
    detached: !IS_WINDOWS,
    stdio: ['ignore', 'pipe', 'pipe'],
  });
  child.stdout.pipe(out);
  child.stderr.pipe(out);
  child.once('exit', (code) => {
    if (!stopping && app.restart && code !== 0 && code !== EXIT_CONFIG) {
      const wasHealthy = Date.now() - startedAt >= HEALTHY_AFTER_MS;
      const delayMs =
        wasHealthy || restartDelayMs === undefined
          ? RESTART_DELAY_MS
          : Math.min(restartDelayMs * 2, RESTART_MAX_DELAY_MS);
      log(
        `${app.name} exited (code ${String(code)}). Starting it again in ` +
          `${String(delayMs / 1_000)} s. Logs: ${path.relative(ROOT, logFile)}`,
      );
      setTimeout(() => {
        if (!stopping) {
          start(app, delayMs);
          log(`${app.name} started again.`);
        }
      }, delayMs);
    } else if (!stopping) {
      log(
        `${app.name} exited (code ${String(code)}). Logs: ${path.relative(ROOT, logFile)}` +
          (app.name === 'simulator' ? '' : '. Press Ctrl+C to stop the demo.'),
      );
    }
  });
  running.set(app.name, child);
  return logFile;
}

function kill(child) {
  if (child.exitCode !== null || child.pid === undefined) {
    return;
  }
  if (IS_WINDOWS) {
    // The whole tree (cmd.exe -> pnpm/uv -> node/python).
    spawnSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore' });
  } else {
    try {
      process.kill(-child.pid, 'SIGTERM');
    } catch {
      // already gone
    }
  }
}

async function stopAll() {
  if (stopping) {
    return;
  }
  stopping = true;
  log('Stopping the apps...');
  // Ctrl+C also reached the apps in this console; give them a moment to exit cleanly
  // (the telemetry worker commits its offsets), then stop whatever is left.
  const deadline = Date.now() + 5_000;
  while (Date.now() < deadline && [...running.values()].some((child) => child.exitCode === null)) {
    await new Promise((resolve) => setTimeout(resolve, 200));
  }
  for (const child of [...running.values()].reverse()) {
    kill(child);
  }
  log('Apps stopped. The infrastructure is still running: `pnpm infra:down` stops it.');
  process.exit(0);
}

function resetLiveState() {
  // REDISCLI_AUTH is set in the Redis container, so redis-cli authenticates by itself.
  const output = runStep('Resetting the live robot state (Redis live:v1 keys)', 'docker', [
    ...COMPOSE,
    'exec',
    '-T',
    'redis',
    'sh',
    '-c',
    "redis-cli --scan --pattern 'live:v1:*' | xargs -r redis-cli DEL",
  ]);
  const deleted = output.trim() === '' ? '0' : output.trim();
  log(`Live state reset (${deleted} keys deleted).`);
}

/** Only a warning: CI and a first run use a plain copy of .env.example. */
function warnAboutPublishedSecrets() {
  const read = (file) => readFileSync(path.join(ROOT, file), 'utf8');
  const names = publishedSecrets(read('.env'), read('.env.example'));
  if (names.length > 0) {
    log(
      `WARNING: .env still has values published in .env.example (${names.join(', ')}). ` +
        'To replace them: node scripts/dev-secrets.mjs',
    );
  }
}

async function main() {
  if (!existsSync(path.join(ROOT, '.env'))) {
    fail('No .env at the repository root. Copy .env.example to .env and fill it in first.');
  }
  warnAboutPublishedSecrets();
  for (const app of APPS) {
    if (!app.skip && app.port !== undefined && (await portInUse(app.port))) {
      fail(
        `Port ${String(app.port)} (${app.name}) is already in use. Stop the running ${app.name} first.`,
      );
    }
  }
  mkdirSync(LOG_DIR, { recursive: true });

  if (!options.has('--skip-setup')) {
    runStep('Starting the infrastructure (Kafka, PostgreSQL, Redis, MongoDB)', 'pnpm', [
      'infra:up',
    ]);
    runStep('Applying the database migrations', 'pnpm', [
      '--filter',
      '@robofleet/backend',
      'db:migrate',
    ]);
    runStep('Building the backend and seeding the users', 'pnpm', [
      '--filter',
      '@robofleet/backend',
      'db:seed',
    ]);
    setupTelemetryHistory();
    if (!options.has('--no-assistant')) {
      setupFleetAgentStores();
    }
  }

  process.on('SIGINT', () => void stopAll());
  process.on('SIGTERM', () => void stopAll());

  for (const app of APPS) {
    if (app.skip) {
      log(`${app.name}: skipped.`);
      continue;
    }
    const logFile = start(app);
    if (app.ready !== undefined) {
      const ready = await waitReady(app.ready, 90_000);
      if (!ready) {
        log(`${app.name} did not become ready. Logs: ${path.relative(ROOT, logFile)}`);
        await stopAll();
        return;
      }
      log(`${app.name} ready on ${new URL(app.ready).origin}`);
    } else {
      log(`${app.name} started.`);
    }
    if (app.name === 'worker' && !options.has('--keep-live-state')) {
      log('Waiting for the worker to consume the backlog of earlier runs...');
      if (!(await waitWorkerCaughtUp(120_000))) {
        log('The worker did not catch up within 2 minutes; resetting the live state anyway.');
      }
      resetLiveState();
    }
  }

  log('');
  log('Demo running. Open http://127.0.0.1:5173');
  log('Log in as observer@robofleet.local with the SEED_OBSERVER_PASSWORD of your .env.');
  log(`App logs: ${path.relative(ROOT, LOG_DIR)}${path.sep}. Ctrl+C stops the demo.`);
}

await main();
