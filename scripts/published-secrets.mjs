// Which secrets of an .env still have the value published in .env.example? Shared by
// scripts/dev-secrets.mjs, which replaces them, and scripts/demo.mjs, which only warns.

import { parseEnv } from 'node:util';

/** The secrets that dev-secrets.mjs may replace; its header says why the others are not here. */
const REPLACEABLE = [
  'JWT_SECRET',
  'SEED_ADMIN_PASSWORD',
  'SEED_FLEET_OPERATOR_PASSWORD',
  'SEED_ROBOTICS_ENGINEER_PASSWORD',
  'SEED_MAINTENANCE_ENGINEER_PASSWORD',
  'SEED_OBSERVER_PASSWORD',
  'SEED_SIMULATOR_PASSWORD',
  'SIM_API_PASSWORD',
];

/** The names whose value in `envText` is the one of `exampleText` (both are .env file contents). */
export function publishedSecrets(envText, exampleText) {
  const env = parseEnv(envText);
  const example = parseEnv(exampleText);
  return REPLACEABLE.filter((name) => env[name] !== undefined && env[name] === example[name]);
}
