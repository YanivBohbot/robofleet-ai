// Creates the Kubernetes Secret that the stores of the Helm chart read (ADR-0021, step K2):
//
//   node scripts/k8s-secrets.mjs             create it, or add the keys it is missing
//   node scripts/k8s-secrets.mjs --rotate    generate new values for every key (fresh volumes only)
//
// The Secret `robofleet-stores` in the namespace `robofleet` holds freshly generated random values:
//   postgres-password, redis-password, mongo-root-password  (32 URL-safe characters each, so a
//                                                            connection URL never needs escaping)
//   kafka-cluster-id                                        (16 random bytes, base64url: the
//                                                            22-character format Kafka expects)
// It never copies the published development values of .env.example, and it never prints a value.
//
// Why a script and not the chart: a Secret written by a Helm template would need its values in a
// values file (in git) or on the command line, and Helm stores every rendered manifest in its
// release history (a Secret per revision). This way the values exist only in the cluster.
//
// Idempotent: when the Secret exists, its values are KEPT. PostgreSQL and MongoDB apply their
// password only when their volume is first initialised, and Kafka refuses a CLUSTER_ID that differs
// from the one formatted on its volume. New values over existing volumes would lock the stores out.
// For the same reason --rotate refuses to run while the namespace has PersistentVolumeClaims.
//
// Options: --namespace <name> (default robofleet), --name <secret> (default robofleet-stores),
//          --rotate, --help. KUBECTL=<path> picks the kubectl binary (default: kubectl on PATH).

import { Buffer } from 'node:buffer';
import { spawnSync } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const KUBECTL = process.env.KUBECTL || 'kubectl';
const FIELD_MANAGER = 'robofleet-k8s-secrets';

// Each key and how to generate its value.
const password = () => randomBytes(24).toString('base64url');
const GENERATORS = {
  'postgres-password': password,
  'redis-password': password,
  'mongo-root-password': password,
  'kafka-cluster-id': () => randomBytes(16).toString('base64url'),
};

const args = process.argv.slice(2);
const options = { namespace: 'robofleet', name: 'robofleet-stores', rotate: false };
for (let i = 0; i < args.length; i += 1) {
  const arg = args[i];
  if (arg === '--help') {
    console.log(
      readFileSync(fileURLToPath(import.meta.url), 'utf8')
        .split('\n')
        .filter((line) => line.startsWith('//'))
        .map((line) => line.slice(3))
        .join('\n'),
    );
    process.exit(0);
  } else if (arg === '--rotate') {
    options.rotate = true;
  } else if ((arg === '--namespace' || arg === '--name') && args[i + 1]) {
    options[arg.slice(2)] = args[i + 1];
    i += 1;
  } else {
    fail(`Unknown option ${arg}. Run with --help.`);
  }
}

// Runs kubectl and returns its result. Values only ever travel on stdin, never in argv (the
// process list is visible to every user of the machine).
function kubectl(kubectlArgs, input) {
  const result = spawnSync(KUBECTL, kubectlArgs, { input, encoding: 'utf8' });
  if (result.error) fail(`Cannot run ${KUBECTL}: ${result.error.message}`);
  return result;
}

function fail(message) {
  console.error(`k8s-secrets: ${message}`);
  process.exit(1);
}

const context = kubectl(['config', 'current-context']);
if (context.status !== 0) fail(`no kubectl context: ${context.stderr.trim()}`);
console.log(`Context ${context.stdout.trim()}, Secret ${options.namespace}/${options.name}`);

// The namespace must exist before the Secret (on a fresh cluster the chart is not installed yet).
if (kubectl(['get', 'namespace', options.namespace, '-o', 'name']).status !== 0) {
  const created = kubectl(['create', 'namespace', options.namespace]);
  if (created.status !== 0) fail(`cannot create the namespace: ${created.stderr.trim()}`);
  console.log(`Namespace ${options.namespace} created`);
}

// The current values, if the Secret exists. Read into memory only; never printed.
const existing = kubectl(['get', 'secret', options.name, '-n', options.namespace, '-o', 'json']);
let current = {};
if (existing.status === 0) {
  current = JSON.parse(existing.stdout).data ?? {};
} else if (!existing.stderr.includes('NotFound')) {
  fail(`cannot read the Secret: ${existing.stderr.trim()}`);
}

if (options.rotate) {
  const pvcs = kubectl(['get', 'pvc', '-n', options.namespace, '-o', 'name']);
  if (pvcs.status !== 0) fail(`cannot list the volume claims: ${pvcs.stderr.trim()}`);
  if (pvcs.stdout.trim() !== '') {
    fail(
      'refusing --rotate: the namespace has PersistentVolumeClaims. Their data was initialised ' +
        'with the current values, and new ones would lock the stores out. Delete the store ' +
        'volumes first (this erases their data), or change the passwords inside each store.',
    );
  }
}

const data = {};
const report = [];
for (const [key, generate] of Object.entries(GENERATORS)) {
  if (!options.rotate && current[key]) {
    data[key] = current[key];
    report.push(`  ${key}: kept`);
  } else {
    data[key] = Buffer.from(generate(), 'utf8').toString('base64');
    report.push(`  ${key}: generated`);
  }
}
// Keys added by hand or by a later step stay as they are.
for (const [key, value] of Object.entries(current)) {
  if (!(key in data)) data[key] = value;
}

if (!report.some((line) => line.endsWith('generated'))) {
  console.log(`${report.join('\n')}\nNothing to change.`);
  process.exit(0);
}

const manifest = {
  apiVersion: 'v1',
  kind: 'Secret',
  type: 'Opaque',
  metadata: {
    name: options.name,
    namespace: options.namespace,
    labels: {
      'app.kubernetes.io/part-of': 'robofleet',
      'app.kubernetes.io/managed-by': FIELD_MANAGER,
    },
  },
  data,
};
// Server-side apply creates or updates in one call and, unlike a client-side `kubectl apply`, does
// not copy the whole Secret into a last-applied-configuration annotation.
const applied = kubectl(
  ['apply', '--server-side', '--force-conflicts', `--field-manager=${FIELD_MANAGER}`, '-f', '-'],
  JSON.stringify(manifest),
);
if (applied.status !== 0) fail(`kubectl apply failed: ${applied.stderr.trim()}`);
console.log(`${report.join('\n')}\nSecret ${options.name} written (values not shown).`);
