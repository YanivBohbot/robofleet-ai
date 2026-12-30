// Replaces the published development secrets of the root .env with random ones:
//
//   node scripts/dev-secrets.mjs
//
// .env.example is public, so anyone can sign an ADMIN token for a backend that kept its JWT_SECRET,
// or log in with its passwords. For JWT_SECRET, the six SEED_*_PASSWORD and SIM_API_PASSWORD, this
// script writes a new value where .env still has the published one. SIM_API_PASSWORD gets the value
// of SEED_SIMULATOR_PASSWORD: it is the same account. A value you chose is kept, and so is every
// other line. It prints the names of the variables, never a value. Running it again changes nothing.
//
// Not replaced:
// - POSTGRES_PASSWORD: PostgreSQL applies it only when its volume is created. A new value would lock
//   the backend out of its database.
// - REDIS_PASSWORD, and the MongoDB, fleet agent and telemetry passwords: other stores and the URLs
//   of this file use them too. Their ports listen on 127.0.0.1 only.
//
// Then run the seed again (it writes the new passwords in the database) and restart the apps.
// `pnpm demo` does both (without --skip-setup).

import { randomBytes } from 'node:crypto';
import { existsSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { parseEnv } from 'node:util';

import { publishedSecrets } from './published-secrets.mjs';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const ENV_FILE = path.join(ROOT, '.env');

function fail(message) {
  console.error(`dev-secrets: ${message}`);
  process.exit(1);
}

/** Changes only the value: `export`, spaces, quotes and a comment on the same line stay. */
function replaceValue(text, name, oldValue, newValue) {
  const line = new RegExp(
    `^([ \\t]*(?:export[ \\t]+)?${name}[ \\t]*=[ \\t]*(["'\`]?))${RegExp.escape(oldValue)}(?=\\2(?:\\s|#|$))`,
    'gm',
  );
  return text.replace(line, (_match, beforeValue) => beforeValue + newValue);
}

/**
 * The old file stays complete until the new one replaces it in one step. Only the owner may read the
 * new one: its secrets are real.
 */
function writeAtomically(file, text) {
  const temporary = `${file}.${randomBytes(6).toString('hex')}.tmp`;
  try {
    writeFileSync(temporary, text, { encoding: 'latin1', flag: 'wx', mode: 0o600 });
    renameSync(temporary, file);
  } catch (error) {
    rmSync(temporary, { force: true });
    fail(`cannot write .env (${error.code}). It was not changed.`);
  }
}

if (process.argv.length > 2) {
  fail('this script takes no option: the comment at its top says what it does.');
}
if (!existsSync(ENV_FILE)) {
  fail('there is no .env at the repository root. Copy .env.example to .env first.');
}
// latin1 maps each byte to one character, so whatever the file holds is written back unchanged.
const text = readFileSync(ENV_FILE, 'latin1');
const example = readFileSync(path.join(ROOT, '.env.example'), 'latin1');

const env = parseEnv(text);
if (env.SIM_API_PASSWORD !== env.SEED_SIMULATOR_PASSWORD) {
  fail(
    'SIM_API_PASSWORD and SEED_SIMULATOR_PASSWORD are different, but they are the password of the ' +
      'same account: the simulator could not log in. Give them the same value in .env, then run ' +
      'this again. Nothing was changed.',
  );
}

const names = publishedSecrets(text, example);
if (names.length === 0) {
  console.log('dev-secrets: .env has none of the published values. Nothing to change.');
  process.exit(0);
}

const simulatorPassword = newSecret();
let newText = text;
for (const name of names) {
  const isSimulator = name === 'SEED_SIMULATOR_PASSWORD' || name === 'SIM_API_PASSWORD';
  newText = replaceValue(newText, name, env[name], isSimulator ? simulatorPassword : newSecret());
}
const notReplaced = publishedSecrets(newText, example);
if (notReplaced.length > 0) {
  fail(`cannot edit the line of ${notReplaced.join(', ')} in .env. Nothing was changed.`);
}
// In a git worktree, .env may be a link to a shared file: replace that file, not the link.
writeAtomically(realpathSync(ENV_FILE), newText);

console.log(`dev-secrets: new random values in .env for:\n  ${names.join('\n  ')}`);
console.log(
  'Next, run the seed again (pnpm --filter @robofleet/backend db:seed) and restart the apps.\n' +
    '`pnpm demo` does both (without --skip-setup). The new login passwords are in .env.',
);

/** 256 random bits in 43 URL-safe characters: no quoting needed in an .env file. */
function newSecret() {
  return randomBytes(32).toString('base64url');
}
