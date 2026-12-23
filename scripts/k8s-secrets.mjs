// Creates the Kubernetes Secret that the stores, the setup Jobs and the apps of the Helm chart read
// (ADR-0021, steps K2 to K4):
//
//   node scripts/k8s-secrets.mjs             create it, or add the keys it is missing
//   node scripts/k8s-secrets.mjs --rotate    generate new values for every key (fresh volumes only)
//
// The Secret `robofleet-stores` in the namespace `robofleet` holds freshly generated random values:
//   postgres-password, redis-password, mongo-root-password  (32 URL-safe characters each, so a
//                                                            connection URL never needs escaping)
//   kafka-cluster-id                                        (16 random bytes, base64url: the
//                                                            22-character format Kafka expects)
// and, since step K3, the passwords the setup Jobs give to accounts and roles (32 characters each):
//   seed-admin-password, seed-fleet-operator-password, seed-robotics-engineer-password,
//   seed-maintenance-engineer-password, seed-observer-password, seed-simulator-password
//                                       the backend seed's users (SEED_<ROLE>_PASSWORD)
//   fleet-agent-db-reader-password      PostgreSQL role fleet_agent_reader
//   fleet-agent-db-writer-password      PostgreSQL role fleet_agent_work_order_writer (INSERT-only)
//   fleet-agent-mongo-reader-password   MongoDB user fleet_agent_mcp_reader
//   telemetry-mongo-writer-password     MongoDB user telemetry_writer (Phase 2 step H1)
// and, since step K4, the backend's own secret:
//   backend-jwt-secret                  JWT_SECRET, the HS256 signing key of the access tokens
//                                       (48 random bytes, 64 characters: above HS256's 256 bits)
// To log in to the dashboard later, read ONE seed password yourself (it is shown only to you):
//   kubectl get secret robofleet-stores -n robofleet \
//     -o jsonpath='{.data.seed-admin-password}' | base64 -d; echo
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
// A key that is missing (a Secret made before step K3, K4 or H1) is generated and added; the others are kept.
//
// Options: --namespace <name> (default robofleet), --name <secret> (default robofleet-stores),
//          --rotate, --allow-any-context (default: only kind-* contexts), --help. KUBECTL=<path> picks the kubectl binary (default: kubectl on PATH).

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
  // Step K3: read by the Helm hook Jobs (templates/jobs/). Each Job sets the account's or role's
  // password from its key on every run, so the Secret stays the source of truth.
  'seed-admin-password': password,
  'seed-fleet-operator-password': password,
  'seed-robotics-engineer-password': password,
  'seed-maintenance-engineer-password': password,
  'seed-observer-password': password,
  'seed-simulator-password': password,
  'fleet-agent-db-reader-password': password,
  'fleet-agent-db-writer-password': password,
  'fleet-agent-mongo-reader-password': password,
  // Phase 2 step H1: read by the telemetry-mongo-db Job, which resets the user's password from it on
  // every run. Not a store key (see STORE_KEYS): it may be added while volumes exist.
  'telemetry-mongo-writer-password': password,
  // Step K4: the backend's JWT_SECRET. Not a store key: a new value only logs every user out (the
  // tokens signed with the old one are refused), so it may be added while volumes exist.
  'backend-jwt-secret': () => randomBytes(48).toString('base64url'),
};

const args = process.argv.slice(2);
const options = {
  namespace: 'robofleet',
  name: 'robofleet-stores',
  rotate: false,
  allowAnyContext: false,
};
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
  } else if (arg === '--allow-any-context') {
    options.allowAnyContext = true;
  } else if (arg === '--namespace' || arg === '--name') {
    const value = args[i + 1];
    // `--namespace --rotate` must not take `--rotate` as the namespace and silently skip it.
    if (!value || value.startsWith('-')) fail(`${arg} needs a value. Run with --help.`);
    options[arg.slice(2)] = value;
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
const contextName = context.stdout.trim();
// The values are meant for the local kind cluster (ADR-0021). Writing them into another cluster by
// mistake (a cloud context left current) needs an explicit --allow-any-context.
if (!contextName.startsWith('kind-') && !options.allowAnyContext) {
  fail(
    `the current context ${contextName} is not a kind cluster. Pass --allow-any-context to use it.`,
  );
}
console.log(`Context ${contextName}, Secret ${options.namespace}/${options.name}`);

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
  try {
    current = JSON.parse(existing.stdout).data ?? {};
  } catch {
    // A JSON parse error quotes the input, which holds the Secret's values: never show it.
    fail('cannot parse the Secret returned by kubectl');
  }
} else if (!existing.stderr.includes('NotFound')) {
  fail(`cannot read the Secret: ${existing.stderr.trim()}`);
}

// Whether the stores already initialised volumes with the current values.
function hasVolumes() {
  const pvcs = kubectl(['get', 'pvc', '-n', options.namespace, '-o', 'name']);
  if (pvcs.status !== 0) fail(`cannot list the volume claims: ${pvcs.stderr.trim()}`);
  return pvcs.stdout.trim() !== '';
}

if (options.rotate) {
  if (hasVolumes()) {
    fail(
      'refusing --rotate: the namespace has PersistentVolumeClaims. Their data was initialised ' +
        'with the current values, and new ones would lock the stores out. Delete the store ' +
        'volumes first (this erases their data), or change the passwords inside each store.',
    );
  }
}

// Keys whose value is written into a store's volume at first start: a new value over an existing
// volume locks the store out, so they are never generated while volumes exist.
const STORE_KEYS = ['postgres-password', 'mongo-root-password', 'kafka-cluster-id'];
const missingStoreKeys = STORE_KEYS.filter((key) => !(key in current));
if (!options.rotate && missingStoreKeys.length > 0 && hasVolumes()) {
  fail(
    `refusing to generate ${missingStoreKeys.join(', ')}: the namespace has PersistentVolumeClaims ` +
      'initialised with an earlier value. Restore the key, or delete the store volumes first.',
  );
}

const data = {};
const report = [];
for (const [key, generate] of Object.entries(GENERATORS)) {
  if (!options.rotate && key in current) {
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
