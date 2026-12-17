// Loads SHORT-LIVED AWS credentials for the fleet agent (Amazon Bedrock) into a Kubernetes Secret
// (ADR-0021 decision 6, step K6):
//
//   aws sso login --profile <profile>                           first, if the profile uses SSO
//   node scripts/k8s-aws-credentials.mjs --profile <profile>
//   kubectl rollout restart deployment/fleet-agent -n robofleet   the agent reads them at start
//
// It runs `aws configure export-credentials --profile <profile> --format process` (AWS CLI v2: the
// CLI's own credential chain, so SSO and assume-role profiles work) and writes the Secret
// `robofleet-aws` in the namespace `robofleet` with exactly three keys, the names boto3 reads:
//   AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_SESSION_TOKEN
// plus the annotation robofleet.dev/expires-at (when they stop working). The fleet agent's
// Deployment reads the Secret with `envFrom` and `optional: true`: without it the agent starts and
// chat answers 503. The Bedrock region is not here: it is a setting of the chart
// (apps.fleetAgent.awsRegion, FLEET_AGENT_AWS_REGION in the fleet-agent-config ConfigMap).
//
// Short-lived only: it accepts only temporary access key ids (ASIA...) with a session token and an
// expiry. An IAM user's long-lived key (AKIA...) or anything else is refused: never in a cluster.
//
// Least privilege: use a profile (an SSO permission set or an assumed role) made for this agent
// only, allowed nothing but the Bedrock calls it makes. Strands' BedrockModel calls Converse and
// ConverseStream, which need bedrock:InvokeModel and bedrock:InvokeModelWithResponseStream (AWS
// docs, "Inference using Converse API"), on the agent's inference profile and on its foundation
// model in each Region the profile routes to (AWS docs, "Prerequisites for inference profiles").
// The policy is in infrastructure/helm/README.md (step K6). Not your administrator profile: these
// credentials sit in the cluster in clear (base64) until they expire. The script prints the
// identity they belong to (`aws sts get-caller-identity`, an ARN, not a secret) so you can check.
// They expire (often after 1 hour, up to the SSO session or role duration): the assistant then
// answers 503 until you run this script again and restart the agent. On a cloud cluster this
// whole script is replaced by the provider's workload identity (EKS Pod Identity), never keys.
//
// It never prints a credential: the CLI's output stays in memory, values travel to kubectl on
// stdin (never in argv), with a server-side apply (no last-applied-configuration copy). Running it
// again replaces the three values.
//
// It refuses to overwrite a Secret of that name that this script did not create (another field
// manager or label).
//
// Options: --profile <name> (required), --namespace <name> (default robofleet, an RFC 1123 label),
//          --name <secret> (default robofleet-aws, an RFC 1123 subdomain),
//          --dry-run (check the credentials, write nothing),
//          --allow-any-context (default: only kind-* contexts), --help.
//          AWS=<path> picks the aws binary, KUBECTL=<path> the kubectl binary (default: on PATH).

import { Buffer } from 'node:buffer';
import { spawnSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const AWS = process.env.AWS || 'aws';
const KUBECTL = process.env.KUBECTL || 'kubectl';
const FIELD_MANAGER = 'robofleet-k8s-aws-credentials';
// Below this, warn: the agent would lose Bedrock soon after its restart.
const WARN_MINUTES = 15;

const args = process.argv.slice(2);
const options = {
  profile: '',
  namespace: 'robofleet',
  name: 'robofleet-aws',
  dryRun: false,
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
  } else if (arg === '--dry-run') {
    options.dryRun = true;
  } else if (arg === '--allow-any-context') {
    options.allowAnyContext = true;
  } else if (arg === '--profile' || arg === '--namespace' || arg === '--name') {
    const value = args[i + 1];
    // `--profile --dry-run` must not take `--dry-run` as the profile name.
    if (!value || value.startsWith('-')) fail(`${arg} needs a value. Run with --help.`);
    options[arg.slice(2)] = value;
    i += 1;
  } else {
    fail(`Unknown option ${arg}. Run with --help.`);
  }
}
if (!options.profile) fail('--profile <name> is required. Run with --help.');
// The profile name goes into the aws command line: keep it to the characters a profile uses.
if (!/^[A-Za-z0-9_.@+=-]+$/.test(options.profile)) fail('--profile has unexpected characters.');
// Kubernetes names (RFC 1123): a namespace is a DNS label, a Secret name a DNS subdomain.
const DNS_LABEL = /^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$/;
if (!DNS_LABEL.test(options.namespace)) fail('--namespace must be an RFC 1123 label.');
if (options.name.length > 253 || !options.name.split('.').every((label) => DNS_LABEL.test(label))) {
  fail('--name must be an RFC 1123 subdomain.');
}

function run(command, commandArgs, input) {
  const result = spawnSync(command, commandArgs, { input, encoding: 'utf8' });
  if (result.error) fail(`Cannot run ${command}: ${result.error.message}`);
  return result;
}

function fail(message) {
  console.error(`k8s-aws-credentials: ${message}`);
  process.exit(1);
}

// 1. The credentials, from the AWS CLI's own chain. Its stdout holds the secret values: it is
//    parsed in memory and never printed. Its stderr (an expired SSO session, an unknown profile)
//    holds no credential and is shown.
const exported = run(AWS, [
  'configure',
  'export-credentials',
  '--profile',
  options.profile,
  '--format',
  'process',
]);
if (exported.status !== 0) {
  fail(
    `aws configure export-credentials failed (exit ${exported.status}): ${exported.stderr.trim()}\n` +
      `If the profile uses SSO, run: aws sso login --profile ${options.profile}`,
  );
}
let credentials;
try {
  credentials = JSON.parse(exported.stdout);
} catch {
  // A JSON parse error quotes the input, which holds the credentials: never show it.
  fail('cannot parse the output of aws configure export-credentials');
}

// 2. Short-lived only (the process format of the AWS SDKs: Version 1, AccessKeyId,
//    SecretAccessKey, SessionToken, Expiration; without Expiration the SDKs treat them as
//    long-term credentials).
const text = (value) => typeof value === 'string' && value.trim() !== '';
if (credentials?.Version !== 1) fail('unexpected output format (Version is not 1)');
if (!text(credentials.AccessKeyId) || !text(credentials.SecretAccessKey)) {
  fail('the output has no AccessKeyId or SecretAccessKey');
}
if (!credentials.AccessKeyId.startsWith('ASIA')) {
  fail(
    'refusing these credentials: only temporary access keys (ASIA...) are accepted, never an IAM ' +
      "user's long-lived key (AKIA...). Use an SSO or assume-role profile.",
  );
}
if (!text(credentials.SessionToken) || !text(credentials.Expiration)) {
  fail(
    'refusing credentials without a session token or an expiry: they are long-lived. Use an SSO ' +
      'or assume-role profile, which gives temporary credentials.',
  );
}
const expiresAt = new Date(credentials.Expiration);
if (Number.isNaN(expiresAt.getTime())) fail('the Expiration is not a valid timestamp');
const minutesLeft = Math.floor((expiresAt.getTime() - Date.now()) / 60_000);
if (minutesLeft <= 0) fail(`the credentials already expired at ${expiresAt.toISOString()}`);
const expiry = `expire at ${expiresAt.toISOString()} (in ${minutesLeft} min)`;
if (minutesLeft < WARN_MINUTES) {
  console.warn(`k8s-aws-credentials: warning: they ${expiry}; log in again for a longer session.`);
}

// The identity they belong to: an ARN (not secret), so a wrong (too powerful) profile shows.
// One free STS call with the same profile; a failure is only a warning.
const identity = run(AWS, [
  'sts',
  'get-caller-identity',
  '--profile',
  options.profile,
  '--output',
  'json',
]);
function callerArnOf(result) {
  if (result.status !== 0) return '';
  try {
    return String(JSON.parse(result.stdout).Arn ?? '');
  } catch {
    return '';
  }
}
const callerArn = callerArnOf(identity);
console.log(
  callerArn
    ? `Credentials of ${callerArn}: check it is the agent's least-privilege role.`
    : 'k8s-aws-credentials: warning: aws sts get-caller-identity failed; identity not checked.',
);

// 3. Only the local kind cluster, unless told otherwise (as scripts/k8s-secrets.mjs).
const context = run(KUBECTL, ['config', 'current-context']);
if (context.status !== 0) fail(`no kubectl context: ${context.stderr.trim()}`);
const contextName = context.stdout.trim();
if (!contextName.startsWith('kind-') && !options.allowAnyContext) {
  fail(
    `the current context ${contextName} is not a kind cluster. Pass --allow-any-context to use it.`,
  );
}
console.log(`Context ${contextName}, Secret ${options.namespace}/${options.name}`);

const KEYS = {
  AWS_ACCESS_KEY_ID: credentials.AccessKeyId,
  AWS_SECRET_ACCESS_KEY: credentials.SecretAccessKey,
  AWS_SESSION_TOKEN: credentials.SessionToken,
};
// Never overwrite a Secret this script did not create (it could be someone else's).
const existing = run(KUBECTL, [
  'get',
  'secret',
  options.name,
  '-n',
  options.namespace,
  '-o',
  'json',
]);
if (existing.status === 0) {
  let labels = {};
  let managers = [];
  try {
    const metadata = JSON.parse(existing.stdout).metadata ?? {};
    labels = metadata.labels ?? {};
    managers = (metadata.managedFields ?? []).map((field) => field.manager);
  } catch {
    // The JSON holds the Secret's values: never show it.
    fail('cannot parse the Secret returned by kubectl');
  }
  const ours =
    labels['app.kubernetes.io/managed-by'] === FIELD_MANAGER &&
    managers.length > 0 &&
    managers.every((manager) => manager === FIELD_MANAGER);
  if (!ours) {
    fail(
      `refusing to overwrite Secret ${options.namespace}/${options.name}: it was not created by ` +
        'this script. Pick another --name, or delete it yourself if it is stale.',
    );
  }
} else if (!existing.stderr.includes('NotFound')) {
  fail(`cannot read the Secret: ${existing.stderr.trim()}`);
}

if (options.dryRun) {
  console.log(
    `Dry run: temporary credentials found; they ${expiry}.\n` +
      `Would write ${Object.keys(KEYS).join(', ')} (values not shown). Nothing written.`,
  );
  process.exit(0);
}

if (run(KUBECTL, ['get', 'namespace', options.namespace, '-o', 'name']).status !== 0) {
  fail(`the namespace ${options.namespace} does not exist (install the chart first)`);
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
    // Not secret: when to run the script again, and which profile they came from.
    annotations: {
      'robofleet.dev/expires-at': expiresAt.toISOString(),
      'robofleet.dev/aws-profile': options.profile,
    },
  },
  data: Object.fromEntries(
    Object.entries(KEYS).map(([key, value]) => [
      key,
      Buffer.from(value, 'utf8').toString('base64'),
    ]),
  ),
};
// Server-side apply: create or replace in one call, no last-applied-configuration annotation.
const applied = run(
  KUBECTL,
  ['apply', '--server-side', '--force-conflicts', `--field-manager=${FIELD_MANAGER}`, '-f', '-'],
  JSON.stringify(manifest),
);
if (applied.status !== 0) fail(`kubectl apply failed: ${applied.stderr.trim()}`);
console.log(
  `Secret ${options.name} written: ${Object.keys(KEYS).join(', ')} (values not shown); they ${expiry}.\n` +
    'The agent reads them only when it starts. Restart it:\n' +
    `  kubectl rollout restart deployment/fleet-agent -n ${options.namespace}`,
);
