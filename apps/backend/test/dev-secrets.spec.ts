// scripts/dev-secrets.mjs, run as a developer would, on a copy: the script finds the .env next to its
// own folder, so a copy in a temporary folder can never touch the real one. The spec lives here
// because the backend owns the rules that the new values must pass.
import { spawnSync } from 'node:child_process';
import {
  chmodSync,
  copyFileSync,
  lstatSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { parseEnv } from 'node:util';

import { validateEnv } from '../src/config/env.validation';
import { readSeedAccounts } from '../src/modules/auth/application/seed-accounts';

const REPOSITORY = join(__dirname, '..', '..', '..');
const EXAMPLE = readFileSync(join(REPOSITORY, '.env.example'), 'utf8').replaceAll('\r\n', '\n');
const REPLACED = [
  'JWT_SECRET',
  'SEED_ADMIN_PASSWORD',
  'SEED_FLEET_OPERATOR_PASSWORD',
  'SEED_ROBOTICS_ENGINEER_PASSWORD',
  'SEED_MAINTENANCE_ENGINEER_PASSWORD',
  'SEED_OBSERVER_PASSWORD',
  'SEED_SIMULATOR_PASSWORD',
  'SIM_API_PASSWORD',
];

/** Windows allows symbolic links only to administrators or in developer mode. */
function canSymlink(): boolean {
  const folder = mkdtempSync(join(tmpdir(), 'robofleet-symlink-'));
  try {
    symlinkSync('target', join(folder, 'link'));
    return true;
  } catch {
    return false;
  } finally {
    rmSync(folder, { recursive: true, force: true });
  }
}

describe('scripts/dev-secrets.mjs', () => {
  let root: string;
  let envFile: string;

  beforeEach(() => {
    root = mkdtempSync(join(tmpdir(), 'robofleet-dev-secrets-'));
    envFile = join(root, '.env');
    mkdirSync(join(root, 'scripts'));
    for (const script of ['dev-secrets.mjs', 'published-secrets.mjs']) {
      copyFileSync(join(REPOSITORY, 'scripts', script), join(root, 'scripts', script));
    }
    writeFileSync(join(root, '.env.example'), EXAMPLE);
  });

  afterEach(() => {
    rmSync(root, { recursive: true, force: true });
  });

  /** Runs the script. Whatever happens, it must not print a value nor leave a temporary file. */
  function run(...args: string[]): { status: number | null; output: string } {
    const files = readdirSync(root);
    const before = files.includes('.env') ? readFileSync(envFile, 'utf8') : '';
    const result = spawnSync(
      process.execPath,
      [join(root, 'scripts', 'dev-secrets.mjs'), ...args],
      {
        encoding: 'utf8',
      },
    );
    const output = result.stdout + result.stderr;
    const after = files.includes('.env') ? readFileSync(envFile, 'utf8') : '';
    for (const env of [parseEnv(before), parseEnv(after)]) {
      for (const name of REPLACED) {
        const value = env[name];
        if (value !== undefined) {
          expect(output).not.toContain(value);
        }
      }
    }
    expect(readdirSync(root)).toEqual(files);
    return { status: result.status, output };
  }

  /** `.env.example` with some lines replaced. */
  function exampleWith(values: Record<string, string>): string {
    return Object.entries(values).reduce(
      (text, [name, line]) => text.replace(new RegExp(`^${name}=.*$`, 'm'), () => line),
      EXAMPLE,
    );
  }

  it('replaces the published values, and nothing else', () => {
    writeFileSync(envFile, EXAMPLE);

    const { status, output } = run();

    expect(status).toBe(0);
    const lines = readFileSync(envFile, 'utf8').split('\n');
    const exampleLines = EXAMPLE.split('\n');
    expect(lines).toHaveLength(exampleLines.length);
    const changed = lines.filter((line, index) => line !== exampleLines[index]);
    expect(changed.map((line) => line.split('=')[0])).toEqual(REPLACED);
    for (const line of changed) {
      expect(line).toMatch(/^\w+=[\w-]{43}$/);
      expect(output).toContain(line.split('=')[0]);
    }
    expect(output).toContain('db:seed');
  });

  it('writes values that the backend and the seed accept outside development', () => {
    writeFileSync(envFile, EXAMPLE);
    run();
    const env = { ...parseEnv(readFileSync(envFile, 'utf8')), NODE_ENV: 'production' };

    expect(() => validateEnv(env)).not.toThrow();
    const passwords = readSeedAccounts(env).map((account) => account.password);
    expect(new Set(passwords).size).toBe(6);
    expect(env).toMatchObject({ SIM_API_PASSWORD: passwords[5] });
  });

  it('changes nothing the second time', () => {
    writeFileSync(envFile, EXAMPLE);
    run();
    const first = readFileSync(envFile);

    expect(run().status).toBe(0);

    expect(readFileSync(envFile).equals(first)).toBe(true);
  });

  it('keeps custom values, CRLF, quotes, comments and bytes that are not UTF-8', () => {
    const text = exampleWith({
      JWT_SECRET: 'JWT_SECRET=my-own-secret-my-own-secret-my-own-secret',
      SEED_ADMIN_PASSWORD: 'export SEED_ADMIN_PASSWORD = "dev-only-admin-pw" # mine',
      SEED_OBSERVER_PASSWORD: '# SEED_OBSERVER_PASSWORD=dev-only-observer-pw',
    }).replaceAll('\n', '\r\n');
    const before = Buffer.concat([Buffer.from(text), Buffer.from([0x23, 0x20, 0xe9, 0x0d, 0x0a])]);
    writeFileSync(envFile, before);

    expect(run().status).toBe(0);

    const after = readFileSync(envFile);
    const oldLines = before.toString('latin1').split('\n');
    const newLines = after.toString('latin1').split('\n');
    const changed = newLines.filter((line, index) => line !== oldLines[index]);
    expect(changed).toHaveLength(6);
    expect(changed[0]).toMatch(/^export SEED_ADMIN_PASSWORD = "[\w-]{43}" # mine\r$/);
    expect(changed.every((line) => line.endsWith('\r'))).toBe(true);
    expect(newLines).toHaveLength(oldLines.length);
  });

  it.each([
    ['only SIM_API_PASSWORD was changed', { SIM_API_PASSWORD: 'SIM_API_PASSWORD=my-own-password' }],
    [
      'only SEED_SIMULATOR_PASSWORD was changed',
      { SEED_SIMULATOR_PASSWORD: 'SEED_SIMULATOR_PASSWORD=my-own-password' },
    ],
    [
      'both were changed, to different values',
      {
        SEED_SIMULATOR_PASSWORD: 'SEED_SIMULATOR_PASSWORD=my-own-password',
        SIM_API_PASSWORD: 'SIM_API_PASSWORD=my-other-password',
      },
    ],
    ['one of them is missing', { SIM_API_PASSWORD: '' }],
  ])('stops without a change when %s: the simulator could not log in', (_case, values) => {
    const text = exampleWith(values);
    writeFileSync(envFile, text);

    const { status, output } = run();

    expect(status).toBe(1);
    expect(output).toContain('SIM_API_PASSWORD');
    expect(output).toContain('SEED_SIMULATOR_PASSWORD');
    expect(readFileSync(envFile, 'utf8')).toBe(text);
  });

  it('stops without a change when it cannot edit the line of a published value', () => {
    const text = exampleWith({ SEED_ADMIN_PASSWORD: 'SEED_ADMIN_PASSWORD="dev-only-admin-pw"x' });
    writeFileSync(envFile, text);

    const { status, output } = run();

    expect(status).toBe(1);
    expect(output).toContain('SEED_ADMIN_PASSWORD');
    expect(readFileSync(envFile, 'utf8')).toBe(text);
  });

  it('takes no option: --help must not change .env', () => {
    writeFileSync(envFile, EXAMPLE);

    expect(run('--help').status).toBe(1);

    expect(readFileSync(envFile, 'utf8')).toBe(EXAMPLE);
  });

  // Windows has no such modes: this one runs in CI.
  (process.platform === 'win32' ? it.skip : it)('lets only the owner read the new .env', () => {
    writeFileSync(envFile, EXAMPLE);
    chmodSync(envFile, 0o644);

    expect(run().status).toBe(0);

    expect(statSync(envFile).mode & 0o777).toBe(0o600);
  });

  (canSymlink() ? it : it.skip)('writes through a symlinked .env (a git worktree)', () => {
    const shared = mkdtempSync(join(tmpdir(), 'robofleet-dev-secrets-shared-'));
    try {
      const target = join(shared, '.env');
      writeFileSync(target, EXAMPLE);
      symlinkSync(target, envFile);

      expect(run().status).toBe(0);

      expect(lstatSync(envFile).isSymbolicLink()).toBe(true);
      expect(readFileSync(target, 'utf8')).not.toBe(EXAMPLE);
      expect(readdirSync(shared)).toEqual(['.env']);
    } finally {
      rmSync(shared, { recursive: true, force: true });
    }
  });

  it('says so when there is no .env', () => {
    const { status, output } = run();

    expect(status).toBe(1);
    expect(output).toContain('.env.example');
  });
});
