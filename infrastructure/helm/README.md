# RoboFleet on Kubernetes (kind + Helm)

> **Status: steps K0 to K6 implemented** (K6 on 2026-12-17): the local cluster, the container images, the four stores (PostgreSQL, Redis, MongoDB, Kafka), the setup Jobs that prepare them, the backend, telemetry worker, simulator and dashboard, the Gateway on http://127.0.0.1:8080, the fleet agent behind `/assistant`, and NetworkPolicies for every pod of the release. **The NetworkPolicies are written but NOT enforced on this laptop, and their effect is untested** (owner decision "option 3", 2026-12-17): kindnet's policy engine needs an nftables feature the Docker Desktop WSL2 kernel lacks (measured below), so the API server stores them and nothing applies them; every pod can still reach every other pod. A network plugin that enforces NetworkPolicy (Calico, Cilium, a kernel with `nft_queue`) would apply them as written. **Real Bedrock answers were checked on 2026-12-27** ([results](../../docs/roadmap/aws-demo-plan.md#step-a1-results-2026-12-27)); the assistant needs short-lived AWS credentials (without them chat answers 503) ([plan](../../docs/roadmap/kubernetes-plan.md), [ADR-0021](../../docs/architecture/adr/0021-local-kubernetes-deployment.md)). This is a **production-like** setup on a laptop, not production: no backups, no TLS, no high availability.

## The two tools in one picture

```
values.yaml + values-kind.yaml ─┐
                                ├─ helm ─► Kubernetes objects (YAML) ─► kubectl / API server ─► pods, volumes, network
templates/*.yaml ───────────────┘          (`helm template` prints them)
```

- **Kubernetes** runs the containers. You describe the state you want (an object: "one backend pod, this image, 512 MiB"), and it keeps reality equal to it: it restarts what crashes and replaces pods one by one on a change.
- **kind** ("Kubernetes in Docker") runs a whole Kubernetes cluster inside one Docker container on this machine.
- **Helm** packages our objects as a **chart**. Templates have holes (`{{ .Values.environment }}`) that a values file fills. Installing the chart makes a **release**; every `upgrade` adds a **revision** you can `rollback` to.
- **kubectl** is the command line that talks to the cluster.

## Prerequisites (installed on 2026-12-16)

| Tool | Version | Installed with |
|---|---|---|
| Docker Desktop | 29.10.2 (8 CPUs, 7.6 GiB for containers) | already there |
| kind | v0.33.0 | `winget install --id Kubernetes.kind --version 0.33.0 --exact` |
| Helm | v4.3.3 | `winget install --id Helm.Helm --version 4.3.3 --exact` |
| kubectl | v1.37.4 | `winget install --id Kubernetes.kubectl --version 1.37.4 --exact` |

kubectl must be within one minor version of the cluster (1.37). This machine also has an older kubectl (1.32, Chocolatey, and one in Docker Desktop): check `kubectl version --client` says 1.37. If not, put `%LOCALAPPDATA%\Microsoft\WinGet\Links` first in `PATH`, or open a new terminal after the install.

## Step K0: create the cluster and install the chart

```bash
# 1. The cluster: one node (a Docker container named robofleet-control-plane), Kubernetes 1.37.0
kind create cluster --config infrastructure/kind/cluster.yaml
kubectl get nodes                      # robofleet-control-plane   Ready   control-plane   v1.37.0
kubectl get pods -A                    # the cluster's own components, all Running

# 2. Check the chart, then look at what Helm would send to Kubernetes
helm lint infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml
helm template robofleet infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml

# 3. Install: release "robofleet" in namespace "robofleet"
helm install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml --namespace robofleet --create-namespace
kubectl get configmap robofleet-platform-info -n robofleet -o yaml

# 4. Change a value (revision 2), then go back to revision 1 (it becomes revision 3)
helm upgrade robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml --set platformInfo.message="upgraded once" -n robofleet
helm rollback robofleet 1 -n robofleet
helm history robofleet -n robofleet

# Clean up
helm uninstall robofleet -n robofleet
kind delete cluster --name robofleet
```

Measured on 2026-12-16: the node became Ready, `helm lint` passed, install, upgrade and rollback worked (`helm history` shows revisions 1 install, 2 upgrade, 3 "Rollback to 1"), and the empty cluster uses **657 MiB** of RAM.

## Step K1: container images

One Dockerfile per app, built from the repository root (the pnpm and uv workspaces). Multi-stage, base images pinned by tag and digest, numeric non-root user, no secret in any layer: configuration comes from the environment.

| Image | Build | Size (measured 2026-12-16, disk / compressed) | User |
|---|---|---|---|
| backend | `docker build -f apps/backend/Dockerfile --target runtime -t robofleet/backend:dev .` | 572 MB / 124 MB | 10001 |
| backend-migrate | `docker build -f apps/backend/Dockerfile --target migrate -t robofleet/backend-migrate:dev .` | 1.04 GB / 208 MB | 10001 |
| telemetry-worker | `docker build -f services/telemetry-worker/Dockerfile -t robofleet/telemetry-worker:dev .` | 225 MB / 55 MB | 10001 |
| simulator | `docker build -f robotics/python-simulator/Dockerfile -t robofleet/simulator:dev .` | 313 MB / 74 MB | 10001 |
| fleet-agent | `docker build -f services/fleet-agent/Dockerfile -t robofleet/fleet-agent:dev .` | 1.05 GB / 266 MB | 10001 |
| frontend | `docker build -f apps/frontend/Dockerfile -t robofleet/frontend:dev .` | 93 MB / 26 MB | 101 |

Load them into the kind node (there is no registry, ADR-0021):

```bash
for i in backend backend-migrate telemetry-worker simulator fleet-agent frontend; do
  kind load docker-image robofleet/$i:dev --name robofleet
done
```

What it teaches: an image is a stack of read-only layers; a multi-stage build keeps compilers and caches out of the final image; a numeric `USER` lets Kubernetes enforce `runAsNonRoot`. CI (the `images` job) builds all six targets on every change to the apps and fails on any CRITICAL vulnerability (Trivy, ADR-0015); nothing is pushed.

## Step K2: the four stores

The stores run in the cluster, each as a **StatefulSet** with one replica, built from the same images, versions, flags and memory limits as `infrastructure/compose/compose.yaml`. Templates: `robofleet/templates/<store>/` (one folder per store; each object has a comment saying what it is and why). Values: the `stores:` section of `values.yaml`; `stores.enabled: false` drops all four (a cloud values file would point the apps at managed services instead).

### What each object is

| Object | Why |
|---|---|
| **StatefulSet** `postgres`, `mongo`, `kafka`, `redis` | Like a Deployment, but each pod has a stable name (`postgres-0`) and its own volume, and two pods of the same identity never run at once. |
| **PersistentVolumeClaim** `data-postgres-0`, `data-mongo-0`, `data-kafka-0` | Made from the StatefulSet's `volumeClaimTemplates`; kind's `standard` class (local-path) gives each a folder inside the node container. The claim outlives the pod: a new pod gets the same data. `helm uninstall` does **not** delete them. |
| **Headless Service** `<store>-headless` (`clusterIP: None`) | Gives the pod its stable DNS name, `kafka-0.kafka-headless.robofleet.svc.cluster.local`. Kafka's sets `publishNotReadyAddresses: true`: the KRaft controller must reach itself at that name **before** it is Ready. |
| **ClusterIP Service** `postgres:5432`, `redis:6379`, `mongo:27017`, `kafka:19092` | The stable addresses the apps will use (steps K3 to K6). |
| **Secret** `robofleet-stores` | The passwords and the Kafka `CLUSTER_ID`. Made by a script, not by the chart (below). |

Store-specific choices:
- **PostgreSQL** mounts its volume at `/var/lib/postgresql` (as compose). The probes run `pg_isready -h 127.0.0.1`: over TCP, so the pod is not Ready while the first-start temporary server (socket only) runs.
- **Redis** has **no volume** (ephemeral read model, ADR-0007): `--save '' --appendonly no --maxmemory 128mb --maxmemory-policy noeviction`. It is a StatefulSet (with no volume) rather than a Deployment because ADR-0021 runs every store as a StatefulSet, and it gives the pod a stable name (`redis-0`) and at most one pod at a time (a Deployment would need `strategy: Recreate` for that; its default rolling update briefly runs two Redis servers behind one Service). The password is fed to `redis-server -` on stdin, so it is neither in the pod spec (`kubectl describe`) nor in the process's command line (checked: PID 1 shows `redis-server *:6379`). The probes read it from `REDISCLI_AUTH`, as compose.
- **MongoDB** keeps `--noscripting --wiredTigerCacheSizeGB 0.25`; probes are `mongosh` ping (no credential), and `HOME=/tmp` keeps mongosh's files out of the data folder.
- **Kafka** is one KRaft node (broker + controller). It advertises `kafka-0.kafka-headless.robofleet.svc.cluster.local:19092`, its quorum voter is `1@<same name>:29093`, auto-create is off, the heap is 512 MB as compose. There is **no host listener**: tools on the host use `kubectl port-forward`. `enableServiceLinks: false` is required: Kubernetes injects `KAFKA_SERVICE_HOST`, `KAFKA_PORT`... for the `kafka` Service, and this image turns every `KAFKA_*` variable into a broker property (checked: `port=tcp://...` and `service.host=...` were written into `server.properties`). Topics come with the Job of step K3.

### Security settings (every store pod)

`runAsNonRoot` with the image's own numeric user (checked with `kubectl exec ... id`): PostgreSQL 70:70, Redis 999:1000, MongoDB 999:999, Kafka 1000:1000. Running as that user from the start means the official entrypoints never need root (they only use it to chown and then switch user). Plus `fsGroup`, `allowPrivilegeEscalation: false`, all capabilities dropped, `seccompProfile: RuntimeDefault`, and a **read-only root filesystem**, with small `emptyDir`s where each image must write: `/tmp` everywhere, the PostgreSQL socket dir, Redis's `/data`, MongoDB's `/data/configdb`, and Kafka's `/opt/kafka/config` (its start script writes the final `server.properties` there) and `/opt/kafka/logs`.

### The Secret: `scripts/k8s-secrets.mjs`

```bash
node scripts/k8s-secrets.mjs            # before the first install: creates robofleet/robofleet-stores
node scripts/k8s-secrets.mjs --help
```

- It generates **fresh random values** (32 URL-safe characters per password; a 22-character base64url `CLUSTER_ID`), never the published values of `.env.example`, and never prints them (it prints the context and, per key, `generated` or `kept`).
- **Idempotent:** an existing Secret keeps its values. PostgreSQL and MongoDB apply their password only when their volume is first initialised, and Kafka refuses a `CLUSTER_ID` that differs from the one on its volume: new values would lock them out. `--rotate` therefore refuses while the namespace has volume claims.
- Values travel to `kubectl` on stdin (never in the command line), with a server-side apply (no `last-applied-configuration` annotation holding a copy).
- **Why not a Secret template in the chart:** its values would have to be in a values file (git) or on the command line, and Helm keeps every rendered manifest in its release history. Checked: `helm get manifest robofleet` contains no Secret.

### Commands

```bash
node scripts/k8s-secrets.mjs
helm lint infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml
helm upgrade --install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml -n robofleet --create-namespace
kubectl get pods,svc,pvc -n robofleet       # 4 pods 1/1 Ready; 3 PVCs Bound (none for redis)

# Reach a store from the host (no host port any more):
kubectl port-forward -n robofleet svc/postgres 15432:5432
```

The images are pulled by the node from Docker Hub the first time (2 to 3 minutes each here). `kind load docker-image` failed for them on this machine with `ctr: content digest sha256:...: not found`. It works for our own images (checked in step K3, below).

### Persistence test (run on 2026-12-16)

1. Wrote a row in PostgreSQL, a document in MongoDB, a key in Redis; created a test topic and produced a message **from another pod** (a temporary `apache/kafka:4.4.0` pod using `kafka.robofleet.svc.cluster.local:19092`), then consumed it there: this proves the advertised listener works for clients.
2. `kubectl delete pod postgres-0 mongo-0 kafka-0 redis-0`: all four came back Ready, bound to the same volumes.
3. The row, the document and both Kafka messages (offsets 0 and 1) were still there; the Kafka node kept its `cluster.id`. The Redis key was gone (expected: ephemeral).
4. Cleaned up: topic deleted, table and database dropped, test pod deleted.

### Measured (2026-12-16)

- Node container (`docker stats robofleet-control-plane`): **876 MiB** before K2, **about 2.07 GiB** with the four stores idle (+1.2 GiB). Per container (`crictl stats`): Kafka 429 MB, MongoDB 219 MB, PostgreSQL 26 MB, Redis 10 MB, 684 MB in all; the other ~0.5 GiB is node overhead (API server, kubelet, page cache) not attributed per process. The compose stack was running on the same Docker VM during every measurement.
- **CPU limits:** a first try with Kafka at 1 CPU and MongoDB at 0.5 CPU was throttled in 80% and 86% of the scheduler periods (the exec probes start a JVM or Node.js inside the same limit), and the Kafka controller's 2 s heartbeat timed out. The limits are now 2 CPUs for Kafka, 1 for PostgreSQL and MongoDB, 0.5 for Redis (requests stay small), and the JVM and mongosh probes run less often (30 s and 20 s).
- Kafka still logs `Unable to send a heartbeat` (INFO: the broker's 2 s heartbeat to its own controller timed out), in bursts. The compose broker on the same Docker VM logged the same message 144 times in the same 2 hours, while the two brokers and the kind node competed for the VM's CPUs. At idle it continues on both: 11 times in 7.5 minutes on the kind broker, 10 times in 4 minutes on the compose broker. Produce and consume worked after the CPU limits were raised, but the first produce (before) timed out once; watch for producer timeouts in step K4.

What it teaches: StatefulSet versus Deployment, volume claims that outlive pods, headless Services and stable DNS names, Secrets kept out of git and out of Helm, pod security settings, and why a CPU limit can break a latency-sensitive process.

## Step K3: the setup Jobs

Four one-off **Jobs** prepare the stores, as Helm **hooks** (a fifth, `telemetry-mongo-db`, came with Phase 2 step H1: see below). Templates: `robofleet/templates/jobs/`; values: the `jobs:` section of `values.yaml` (`jobs.enabled: false` drops them all, `jobs.<name>.enabled: false` one of them).

| Order (hook weight) | Job | Image | What it does |
|---|---|---|---|
| 0 | `kafka-topics` | `apache/kafka:4.4.0` (the broker's) | Waits for the broker, then creates the topics of `jobs.kafkaTopics.topics` with `--if-not-exists`, exactly as the compose `kafka-init` service: `robot.telemetry.v1`, 3 partitions, RF 1, `retention.ms=86400000`, `cleanup.policy=delete`; since Phase 2 step H4 also `dlq.telemetry-ingest`, 1 partition, 14 days and 512 MiB, `max.message.bytes=1100000` |
| 10 | `backend-migrate` | `robofleet/backend-migrate:dev` | The image's own command: `prisma migrate deploy`, then the seed (one user per role + `simulator@robofleet.local`), with `NODE_ENV=production` |
| 20 | `fleet-agent-db` | `robofleet/fleet-agent:dev` | `robofleet-fleet-agent-db`: schema `fleet_agent`, its migrations and FICTIONAL maintenance rows, the read-only role `fleet_agent_reader`, the INSERT-only role `fleet_agent_work_order_writer` |
| 30 | `fleet-agent-mongo-db` | `robofleet/fleet-agent:dev` | `robofleet-fleet-agent-mongo-db`: the `fleet_agent` collections (validators, unique keys), the FICTIONAL notes and reports, the user `fleet_agent_mcp_reader` (role `read`) |
| 40 | `telemetry-mongo-db` (Phase 2 step H1) | `robofleet/telemetry-worker:dev` | `robofleet-telemetry-worker-db`: the `telemetry` database, the time-series collection `samples` (`ingested_at`, `meta`, TTL `jobs.telemetryMongoDb.ttlSeconds`, 30 days), its index `{ meta.robot_id: 1, occurred_at: -1 }`, the user `telemetry_writer` (custom role `telemetry_samples_writer`: `insert` on `telemetry.samples` only) |

### How the hooks are wired, and why

- **`post-install,pre-upgrade`.** On a first install the stores are created by the same release, so a `pre-install` Job would start before they exist: the Jobs run **after** the install. On an upgrade the stores already exist, and the migrations must run **before** the new application pods roll out (step K4), not after: the usual migration pattern. (`post-upgrade` would let a new backend start against the old schema.)
- **When `pre-upgrade` stalls.** Pre-upgrade hooks run before any object of the upgrade is applied. Two cases end in a Job that waits until its 10-minute deadline, then a failed upgrade:
  - the upgrade **brings the stores into the release** (a release from before K2, or `stores.enabled` turned on): the Jobs wait for Services that do not exist yet. Run that one upgrade with `--no-hooks` (or `--set jobs.enabled=false`), then upgrade again normally;
  - the Secret **lacks a K3 key** (the script was not run): the pod stays in `CreateContainerConfigError`, which a Job does not count as a failure. Always run `node scripts/k8s-secrets.mjs` before `helm upgrade`.
- **Rollback does not undo a migration.** `helm rollback` does not run the pre-upgrade hooks, and Prisma migrations only go forward: a rollback restores the old manifests over the new schema. Matters from step K4 on (the backend Deployment); a migration must stay compatible with the previous backend version.
- **Order:** Helm runs the hooks one at a time, lowest weight first, and waits for each Job to complete. A failed Job stops the command (`helm upgrade` fails, the release is marked failed).
- **Waiting for the stores:** Helm 4's default `--wait=hookOnly` waits for the hooks, **not** for the StatefulSets, so on a fresh install the Jobs start while the stores are still starting. Each Job therefore waits itself: an init container (`pg_isready`, or `mongosh` ping, with the store's own image) or a loop in the script (Kafka). `activeDeadlineSeconds: 600` bounds the wait, and `backoffLimit: 3` retries a failed pod with back-off. Pass `--timeout` above 5 minutes (the default applies to each hook).
- **`hook-delete-policy: before-hook-creation`:** the previous run's Job is deleted just before the next one is created (otherwise the second `helm upgrade` fails with "already exists"). Succeeded **and** failed Jobs are kept until then, so their logs can be read. Hooks are **not** part of the release: `helm uninstall` leaves the Jobs (and, as in K2, the volume claims): `kubectl delete jobs -n robofleet -l app.kubernetes.io/component=setup-job`.
- **Idempotent, so every upgrade re-runs them safely:** topics `--if-not-exists` (it does **not** change the partitions or config of an existing topic); Prisma applies only the migrations missing from `_prisma_migrations`; the seed upserts by email; the fleet agent's SQL is idempotent and its roles are updated; MongoDB documents are inserted only if missing. A re-run also re-applies every password from the Secret, so the Secret is the source of truth.
- **Pods:** `restartPolicy: Never` (a failed pod stays, with its logs), no service account token, `enableServiceLinks: false`, non-root numeric user (10001 for our images, 1000 for Kafka), read-only root filesystem with an `emptyDir` on `/tmp` (`HOME=/tmp`; Prisma's update check is off with `CHECKPOINT_DISABLE=1`), all capabilities dropped, `RuntimeDefault` seccomp, requests and limits.

### Secrets and connection URLs

`node scripts/k8s-secrets.mjs` now also generates, in the same Secret `robofleet-stores`, the passwords the Jobs give to accounts and roles: `seed-<role>-password` for the six seeded users, `fleet-agent-db-reader-password`, `fleet-agent-db-writer-password` and `fleet-agent-mongo-reader-password`. On an existing Secret it adds only the missing keys (`generated`) and keeps the others (`kept`). The published `.env.example` values are never used, and `FLEET_AGENT_ALLOW_DEV_SECRETS` is not set: those commands still refuse the published examples. `--rotate` still refuses while volume claims exist (it would also change the store passwords). To change one account's or role's password, remove its key from the Secret (`kubectl patch secret robofleet-stores -n robofleet --type=json -p '[{"op":"remove","path":"/data/seed-admin-password"}]'`), run the script (it generates the missing key) and `helm upgrade` (the Jobs apply it).

The connection URLs (`DATABASE_URL`, `FLEET_AGENT_DB_ADMIN_URL`, `FLEET_AGENT_MONGO_ADMIN_URL`) are built by Kubernetes from a variable declared just before them: `postgresql://robofleet:$(POSTGRES_PASSWORD)@postgres:5432/robofleet`. Kubernetes expands `$(...)` when it starts the container; the pod spec and Helm's release keep the literal text. Checked: none of the six passwords appears in `helm get hooks` or in the Jobs' and pods' YAML. The generated passwords are base64url, so they need no percent-encoding in a URL.

**Log in later with a seeded user** (K4/K5): the emails are `admin@robofleet.local`, `fleet-operator@...`, `robotics-engineer@...`, `maintenance-engineer@...`, `observer@...`. Read one password yourself (it is printed only in your terminal):

```bash
kubectl get secret robofleet-stores -n robofleet -o jsonpath='{.data.seed-admin-password}' | base64 -d; echo
```

### Commands

```bash
# the two images the Jobs use (the store images are already on the node since K2)
kind load docker-image robofleet/backend-migrate:dev --name robofleet
kind load docker-image robofleet/fleet-agent:dev --name robofleet
node scripts/k8s-secrets.mjs                     # adds the K3 keys, keeps the others
helm lint infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml
helm upgrade --install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml -n robofleet --create-namespace --timeout 12m

kubectl get jobs -n robofleet -l app.kubernetes.io/component=setup-job     # 4 Complete
kubectl logs job/backend-migrate -n robofleet                              # migrations + "Seeded 6 users"
```

`values-kind.yaml` sets `images.pullPolicy: Never`: our images exist only inside the node, so a forgotten `kind load` fails at once with `ErrImageNeverPull` instead of a slow failing pull from Docker Hub.

**`kind load docker-image` and the K2 error.** Docker Desktop here uses the containerd image store (`docker info`: `driver-type io.containerd.snapshotter.v1`). Loading our own images works (backend-migrate: 1 min 42 s; fleet-agent too; `crictl images` on the node lists both). The likely cause of the K2 failure is that the Docker Hub images are multi-platform indexes of which only the amd64 image was pulled, so the export misses the other platforms' content; our images are single-platform local builds. Not proven; no Docker Desktop setting was changed.

### Verified on 2026-12-16

- `helm lint`: 0 failures. Rendering with `--set jobs.enabled=false` gives 0 Jobs.
- **Upgrade of the K2 release (revision 7, the `pre-upgrade` path):** completed in 59 s; the four Jobs `Complete` (topics 21 s, migrate + seed 15 s, agent PostgreSQL 10 s, agent MongoDB 10 s).
  - Topics: `robot.telemetry.v1`, `PartitionCount: 3`, `ReplicationFactor: 1`, `cleanup.policy=delete,retention.ms=86400000`.
  - PostgreSQL: both migrations applied in `_prisma_migrations`; `identity.users` holds 6 users (ADMIN 2, one per other role); tables `identity.users`, `fleet.robots`, `fleet_agent.maintenance_event` (9 fictional rows), `fleet_agent.maintenance_work_order`; roles `fleet_agent_reader` (not superuser, `default_transaction_read_only=on`, SELECT on the two tables) and `fleet_agent_work_order_writer` (INSERT on `maintenance_work_order` only).
  - MongoDB: collections `incident_notes` (6 documents) and `shift_reports` (3); user `fleet_agent_mcp_reader` with role `read` on `fleet_agent` only.
  - Pods ran as uid 10001 (1000 for Kafka), `runAsNonRoot`, read-only root filesystem.
- **Second upgrade (revision 8), idempotency:** all four `Complete` again; same topic id; "No pending migrations to apply"; still 6 users and 9 maintenance rows; "0 new" MongoDB documents.
- **Fresh install (the `post-install` path)** of a throwaway release in its own namespace, without `--wait`: the topics Job waited twice for Kafka, then all four completed in 73 s with the same results; the namespace was then deleted.
- Memory (`docker stats robofleet-control-plane`, node container, compose stopped): 2.37 GiB before, 2.43 to 2.65 GiB while the Jobs ran, 3.19 GiB with a second full release (stores + Jobs) next to the first. The Jobs are short-lived; their memory is freed when their pods end.

What it teaches: Job and pod restart policy, back-off and deadlines, init containers, Helm hooks and their weights and delete policies, why `pre-upgrade` suits migrations, and why a setup step must be idempotent.

## Step K4: the backend, the telemetry worker and the simulator

Three **Deployments**, one template folder each (`robofleet/templates/backend/`, `telemetry-worker/`, `simulator/`), each with its own **ConfigMap**. Values: the `apps:` section of `values.yaml` (`apps.enabled: false` drops all three, `apps.<name>.enabled: false` one of them), the images under `images:`, the addresses under `connections:`.

| Object | What it is, and why |
|---|---|
| **Deployment** `backend` + **Service** `backend:3000` | The NestJS API. 1 replica (the login throttle is in memory, ADR-0021). Rolling update with `maxSurge: 1, maxUnavailable: 0`: the new pod must be Ready before the old one stops |
| **Deployment** `telemetry-worker` | Consumes `robot.telemetry.v1` (group `telemetry-ingest`) into Redis `live:v1`. No Service: nothing calls it. 1 replica, `strategy: Recreate` since Phase 2 step H5 (its liveness monitor must not run twice during an upgrade, ADR-0022) |
| **Deployment** `simulator` | `scenarios/warehouse-1.yaml --sink kafka --duration-s 86400 --real-time-factor 1`, 1 replica, `strategy: Recreate` (a rolling update would briefly run two simulators publishing the same robots) |
| **ConfigMap** `backend-config`, `telemetry-worker-config`, `simulator-config` | The non-secret settings, read with `envFrom` (ADR-0021 decision 6). Each pod template carries `checksum/config`, the hash of its ConfigMap: a ConfigMap change alone does not restart pods, a changed hash does, and only that app's |

### Configuration and secrets

- **Backend:** `NODE_ENV=production` (so the published `JWT_SECRET` is refused), `BACKEND_HOST=0.0.0.0` (already a setting: no code change), `BACKEND_PORT`, `BACKEND_ALLOWED_HOSTS` (the Service's full name, which the simulator and the fleet agent send as `Host`; any other name gets a 403, ADR-0011), `LOG_LEVEL`, `REDIS_URL` in the ConfigMap; `DATABASE_URL` (built from `$(POSTGRES_PASSWORD)`, as the Jobs), `REDIS_PASSWORD` and `JWT_SECRET` from the Secret. That is every variable of `apps/backend/src/config/env.validation.ts`.
- **`backend-jwt-secret`**, a new key of `node scripts/k8s-secrets.mjs`: 48 random bytes (64 characters, above HS256's 256 bits). The script adds it to an existing Secret and keeps every other key (it is not a store key: a new value only logs everyone out). Run the script before `helm upgrade`, as for K3.
- **Worker:** `KAFKA_BOOTSTRAP_SERVERS=kafka:19092`, `TELEMETRY_GROUP_ID`, `REDIS_URL`, `WORKER_HEALTH_FILE=/tmp/...` (on an `emptyDir`), the commit settings, the history settings of Phase 2 step H2 (`TELEMETRY_MONGO_URL`, `TELEMETRY_BATCH_MAX_RECORDS`, `TELEMETRY_BATCH_MAX_WAIT_MS`, `TELEMETRY_MAX_RECORD_BYTES`) `TELEMETRY_DEDUPE_TTL_S` (step H3, `apps.telemetryWorker.dedupeTtlSeconds`, default 900) and `TELEMETRY_DLQ_TOPIC` (step H4, `apps.telemetryWorker.dlqTopic`, default `dlq.telemetry-ingest`), `LIVENESS_STALE_AFTER_S`, `LIVENESS_OFFLINE_AFTER_S` and `LIVENESS_FALLBACK_AFTER_S` (step H5, `apps.telemetryWorker.liveness.*`, defaults 3, 10 and 0); `REDIS_PASSWORD` and `TELEMETRY_MONGO_WRITER_PASSWORD` from the Secret.
- **Simulator:** `SIM_IN_CLUSTER=true`, `SIM_API_BASE_URL=http://backend.<namespace>.svc.cluster.local.:3000` (absolute name, trailing dot), `SIM_API_EMAIL`, `KAFKA_BOOTSTRAP_SERVERS`; `SIM_API_PASSWORD` from `seed-simulator-password`.
- **`enableServiceLinks: false` on every app**, not only Kafka: the `backend` Service would inject `BACKEND_PORT=tcp://10.96.x.x:3000` into pods started after it, and the backend reads `BACKEND_PORT` as its own port and refuses to start.
- **The Jobs keep their inline addresses.** They are hooks: on an upgrade, `pre-upgrade` runs **before** the release's objects are applied, so on the first upgrade that adds the ConfigMaps they do not exist yet (the Job would wait in `CreateContainerConfigError` until its deadline), and later a Job would read the previous revision's values. The apps' ConfigMaps and the Jobs both render from `connections:` in `values.yaml`, the one source of truth.

### The simulator's in-cluster rule (code change, ADR-0021)

Outside a cluster the simulator refuses plain `http` to anything but the loopback: the service-account password is in the login body. With `SIM_IN_CLUSTER=true` (off by default, only the chart sets it), plain `http` is also accepted for exactly `<service>.<namespace>.svc.cluster.local.`, with **one trailing dot**, and only when `KUBERNETES_SERVICE_HOST` is set (the kubelet sets it in every container, `enableServiceLinks: false` included; checked). The dot makes the name absolute: without it the name has 4 dots, under the pods' default `ndots:5`, so the resolver first tries it with each search-list suffix appended, and a wildcard record in a search domain inherited from the host would receive the login. Relative names (`backend`, or the full name without its dot), IP addresses (a ClusterIP included), other cluster domains, look-alike suffixes, percent-encoded or non-ASCII names and ports outside 1-65535 are still refused; any value of the flag other than `true`/`false` is a configuration error. As defence in depth the simulator pod sets `dnsConfig` `ndots:1`. Tests: `robotics/python-simulator/tests/test_kafka_mode.py`. In the cluster the login crosses the pod network in clear text; the NetworkPolicies of step K6 are meant to be the control there (`backend:3000` from the Gateway, the simulator and the fleet agent only), but **they are not enforced on this laptop** (see step K6), so here that control is absent. **A `security-reviewer` item.** A cluster domain other than `cluster.local` is refused by the code: the simulator would exit 2 with a clear message.

### Probes, and the order with the K3 Jobs

| App | startup | readiness | liveness |
|---|---|---|---|
| backend | `GET /health/live`, up to 60 s | `GET /health/ready` (PostgreSQL and Redis answer), every 10 s | `GET /health/live` (no dependency: a database outage never restarts it), every 20 s |
| telemetry worker | heartbeat file younger than 30 s, up to 2 min | same, every 15 s | heartbeat file younger than **240 s**, every 30 s, 3 failures in a row (10 s timeout each: one interpreter start took over 5 s under CPU contention) |
| simulator | none | none | none: no HTTP, no heartbeat; a failed login, registration or delivery ends the process (exit 1) and the kubelet restarts it with back-off |

- **The init container applies the simulator's own rule first:** it builds `KafkaModeConfig` from the environment, so the password is never sent to a URL the simulator itself would refuse (it exits 2 instead).
- **The worker's probe checks the heartbeat file's age**, with the image's own Python (`os.stat(...).st_mtime`); a missing file fails. The worker beats every 5 s between batches, and stops while it waits out a Redis outage: up to the 150 s batch deadline plus one record's 56 s retry budget. A liveness limit under about 206 s would kill it in the middle of a recovery, hence 240 s. Each check starts a Python interpreter, so they run every 15 to 30 s.
- **Upgrade:** the Jobs are `pre-upgrade`, so the migrations are applied before the new backend rolls out.
- **First install:** the Deployments start at the same time as the `post-install` Jobs. The backend can be Ready (it only checks `SELECT 1` and Redis) before the migrations. The simulator's **init container** (`wait-for-backend-and-seed`, the simulator image's Python, no extra image) waits for `/health/ready`, then for its own service account to log in, which proves the seed ran (and the topics Job, which runs first). One login try every 20 s at most, a 429 waits for its `Retry-After`; the token is never read and nothing secret is printed. The worker needs no wait: it subscribes and retries until the topic exists.
- **Shutdown** (`terminationGracePeriodSeconds`): backend 30 s (Nest's shutdown hooks close the pools), worker 30 s (finishes the record, commits, closes; normally under 2 s), simulator 10 s. The simulator has **no SIGTERM handler**: it stops at once and loses what is still in the producer's buffer (a few hundred ms of telemetry); the next pod starts a new `boot_epoch`.

### Resources (requests / limits)

| App | CPU | Memory |
|---|---|---|
| backend | 100m / 1 | 192Mi / 512Mi |
| telemetry worker | 50m / 500m | 96Mi / 256Mi |
| simulator | 50m / 500m | 96Mi / 256Mi (init container 32Mi / 96Mi) |

### Commands

```bash
# the three app images (the simulator's changed in K4: rebuild it first)
docker build -f robotics/python-simulator/Dockerfile -t robofleet/simulator:dev .
for i in backend telemetry-worker simulator; do kind load docker-image robofleet/$i:dev --name robofleet; done
node scripts/k8s-secrets.mjs                       # adds backend-jwt-secret, keeps the others
helm upgrade --install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml -n robofleet --create-namespace --timeout 12m
# Helm 4 waits for the hooks only: wait for the Deployments yourself
for d in backend telemetry-worker simulator; do kubectl rollout status deployment/$d -n robofleet; done

kubectl port-forward -n robofleet svc/backend 3000:3000      # then, in another terminal:
curl http://127.0.0.1:3000/health/ready
```

A rebuilt image with the same `dev` tag is not a change for Kubernetes: after `kind load`, run `kubectl rollout restart deployment/<name> -n robofleet`.

**Log in and list the robots** without the password reaching the screen, a shell variable or any command line (it travels on pipes only; the login throttle allows 5 tries per minute: log in once, keep the token):

```bash
TOKEN=$(kubectl get secret robofleet-stores -n robofleet -o jsonpath='{.data.seed-admin-password}' \
  | python -c 'import base64,json,sys; print(json.dumps({"email":"admin@robofleet.local","password":base64.b64decode(sys.stdin.read()).decode()}))' \
  | curl -s -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:3000/api/v1/auth/login \
  | python -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:3000/api/v1/robots
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:3000/api/v1/robots/live
```

**Upgrade and rollback:** `helm upgrade ... --set apps.backend.logLevel=debug` changes `backend-config`, so only the backend rolls; `helm rollback robofleet <revision>` puts the previous ConfigMap and pod template back (and does not re-run the hooks).

### Verified on 2026-12-16

- `helm lint`: 0 failures. `--set apps.enabled=false` renders no Deployment; each `apps.<name>.enabled=false` drops only that app.
- `node scripts/k8s-secrets.mjs`: `backend-jwt-secret: generated`, the 13 other keys `kept`; a second run: `Nothing to change.`
- **Upgrade of the K3 release (revision 10):** `helm upgrade` completed in 49 s (the four hook Jobs ran again first); the three Deployments were Ready about 13 s later, 0 restarts. Pods run as uid 10001 (`kubectl exec ... id`).
- **Data path:** the simulator logged in, registered 5 robots (`created: true`) and started publishing; the worker was assigned the 3 partitions. Through `kubectl port-forward`: `/health/ready` 200 (`postgres` and `redis` up), `/health/live` 200, admin login with the recipe below (password piped from the Secret, never printed), `GET /api/v1/robots` = 5 robots `rbt-sim-amr-0001` to `0005`, `GET /api/v1/robots/live` = 5 robots `ONLINE`. Redis: 5 hashes `live:v1:robot:*` plus the sorted set `live:v1:last_seen` (5 members); `last_sequence` of one robot went 290 → 308 in 5 s.
- **Init container through the simulator's own check (revision 13):** the init script builds `KafkaModeConfig` first. With `SIM_API_BASE_URL=http://backend.robofleet.svc.example.org:3000` it printed `configuration refused: ... must use https ...` and exited 2 before any request (checked with `docker run` of the same script and image). On the cluster: "backend Ready and seed done", only the simulator pod was replaced (`Recreate`), 5 × "robot already registered" (idempotent), 0 restarts.
- **Self-healing:** `kubectl delete` of the backend and worker pods: both replacements Ready in 9 s. Streaming the worker's log during a delete: `worker stopped` (302 records applied), `partitions revoked` (its offsets committed), `kafka consumer closed`; the delete returned in 1 s.
- **Upgrade then rollback:** `--set apps.backend.logLevel=debug` (revision 11): only the backend pod was replaced (worker and simulator kept their pods), `LOG_LEVEL=debug` in the pod. `helm rollback robofleet 10` (revision 12, "Rollback to 10"): the backend came back on its earlier ReplicaSet (same pod-template hash) with `LOG_LEVEL=info` in 6 s; `/health/ready` 200 and 5 live robots afterwards.
- **First install (the `post-install` path)** of a throwaway release in its own namespace: `helm install` returned in 103 s, the three apps were Ready at 106 s with **0 restarts**. The simulator's init container logged 11 × "waiting for the backend to be Ready", then a login answered 500 (no tables yet), then 401 (not seeded yet), then "backend Ready and seed done". The worker logged 63 `kafka client error` warnings, the first at its start while the broker and topic did not exist yet (when the last one came was not checked), and Redis then held the 5 robots' hashes. The namespace was then deleted.
- **No secret in the release:** none of the Secret's 14 values appears in `helm get manifest`, `helm get hooks`, `helm get values --all`, or the Deployments', pods' and ConfigMaps' YAML.
- **Memory and CPU** (compose stopped): node container (`docker stats robofleet-control-plane`) **2.54 GiB before K4, 2.85 GiB with the three apps** (2.84 to 3.04 GiB over 15 s); 3.89 GiB while the throwaway second release ran. Per container (`crictl stats`): backend 101 MB, simulator 42 MB, worker 37 MB; Kafka 511 MB, MongoDB 227 MB, PostgreSQL 35 MB, Redis 11 MB. Node CPU 27 to 70 % of one core at steady state (Kafka's JVM probes are the spikes), about 400 % during the second install.
- **Kafka heartbeat (K2 risk):** the broker still logs `Unable to send a heartbeat` (8 times in 15 minutes). The simulator logged one transient `Failed to acquire idempotence PID ... Coordinator load in progress: retrying` at its start, then no producer error or timeout and 0 restarts. Not proven over hours.

What it teaches: Deployment, ReplicaSet and rolling update (`maxSurge`/`maxUnavailable`, `Recreate`), Service and readiness, startup/readiness/liveness probes (HTTP and exec) and why liveness must not check dependencies, init containers for ordering, ConfigMaps with `envFrom` and the checksum annotation, requests and limits, `helm upgrade` and `helm rollback`.

## Step K5: the dashboard and the entry point

The dashboard is on **http://127.0.0.1:8080**, login included. One **Gateway** sends `/` to the dashboard and `/api` to the backend. **NGINX Gateway Fabric** (NGF) implements it; it is a third-party chart installed apart from ours. The login limit is global on the laptop, by decision (see below).

| Object | What it is, and why |
|---|---|
| **Deployment** `frontend` + **Service** `frontend:8080` | The dashboard image of K1: the Vite build on unprivileged nginx (uid 101), `/assets/` cached for a year, any other unknown path answers `index.html` (single-page-app fallback). No ConfigMap and no secret. Probes on `/` (nginx answers it from its own files, no dependency). Read-only root filesystem; nginx writes its pid file and temp folders to a `/tmp` `emptyDir` |
| **Gateway** `robofleet` | `templates/gateway/gateway.yaml`: one HTTP listener on port 80 (`gateway.listenerPort`), class `nginx` (`gateway.className`, the GatewayClass NGF's chart creates). Standard Gateway API v1 only. Off in `values.yaml`, on in `values-kind.yaml` |
| **HTTPRoute** `frontend`, `api` (and `assistant` at K6) | `templates/gateway/httproutes.yaml`: `/` → `frontend:8080`, `/api` → `backend:3000`, `/assistant` → `fleet-agent:8100` (`gateway.routes.assistant: false` until K6). No prefix rewriting: the dashboard calls same-origin `/api/v1/...` and `/assistant/v1/...`, as through the Vite dev proxy. The longest prefix wins, so `/` takes only the rest. `/health/*` is outside `/api`, so it is never exposed |
| NGF's **control plane** (namespace `nginx-gateway`) | Watches the Gateway API objects; for our Gateway it creates the **data plane**, Deployment and Service `robofleet-nginx` **in our namespace** (labels `app.kubernetes.io/instance=ngf`, not part of our release). The Service is a NodePort, fixed at 30080, which `infrastructure/kind/cluster.yaml` publishes on 127.0.0.1:8080 |
| **CRDs** | The Gateway API v1.7.0 standard channel (10 CRDs and a `safe-upgrades` ValidatingAdmissionPolicy), cluster-wide |

Why nginx in the frontend image does not proxy `/api` itself: on the frontend Service, `/api/v1/robots` answers `index.html` with 200 (the fallback). The Gateway's `/api` route must claim it first.

### Install (once per cluster) and uninstall

```bash
# 1. Gateway API CRDs, pinned to the NGF release (v1.7.0, standard channel)
kubectl kustomize "https://github.com/nginx/nginx-gateway-fabric/config/crd/gateway-api/standard?ref=v2.9.2" \
  | kubectl apply --server-side -f -
# 2. NGF from its official chart (ghcr.io), our values: NodePort 30080, measured limits, no telemetry
helm install ngf oci://ghcr.io/nginx/charts/nginx-gateway-fabric --version 2.9.2 \
  --namespace nginx-gateway --create-namespace \
  -f infrastructure/helm/nginx-gateway-fabric/values-kind.yaml --wait
kubectl get gatewayclass nginx                    # ACCEPTED True
# 3. Our chart, as before (values-kind.yaml turns the Gateway on)
kind load docker-image robofleet/frontend:dev --name robofleet
node scripts/k8s-secrets.mjs
helm upgrade --install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml --namespace robofleet --timeout 12m
kubectl get gateway,httproute -n robofleet        # PROGRAMMED True
# Open http://127.0.0.1:8080 and log in (the admin's password: see NOTES / step K3)
```

Uninstall, in this order (our Gateway first, so NGF removes its data plane):

```bash
helm upgrade robofleet infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml \
  -n robofleet --set gateway.enabled=false --timeout 12m
helm uninstall ngf -n nginx-gateway
# The CRDs stay: deleting them deletes every Gateway API object in the cluster. Only on purpose:
# kubectl kustomize "https://github.com/nginx/nginx-gateway-fabric/config/crd/gateway-api/standard?ref=v2.9.2" | kubectl delete -f -
```

The login recipe of step K4 works through the Gateway: replace `http://127.0.0.1:3000` with `http://127.0.0.1:8080`, no port-forward needed.

### The login limit is global on the laptop (decision, ADR-0021)

The backend allows 5 logins per minute **per client address**. Behind the Gateway every browser has the same address, so it is 5 per minute **for everyone**: a sixth try answers `429` with `Retry-After: 60`. Wait a minute. Running the Playwright suite (3 specs log in) and using the dashboard at the same time can hit it. Trusting the Gateway's `X-Forwarded-For` would not help on kind: the data plane itself sees one address for every client (measured below). The option for a real deployment is described in ADR-0021.

### Verified on 2026-12-16

- `helm lint` (kind values, and default values): 0 failures. With the default values: 0 Gateway, 0 HTTPRoute; kind values: 1 Gateway, 2 HTTPRoutes; with the assistant route: 3. `helm template` fails with a clear message if `gateway.enabled=true` has no `gateway.className`.
- **Frontend alone** (revision 16, through `kubectl port-forward svc/frontend`): `/` 200 `no-cache`; `/fleet/robot-1` 200 `index.html`; `/assets/index-<hash>.js` 200 `max-age=31536000, immutable`; `/assets/nope.js` 404. `id`: `uid=101(nginx) gid=101(nginx)`; entrypoint log `can not modify /etc/nginx/conf.d/default.conf (read-only file system?)`, as expected.
- **NGF:** CRDs applied (bundle v1.7.0, standard), `helm install` deployed; the control plane Ready, the cert-generator Job Complete, GatewayClass `nginx` Accepted. Images: `ghcr.io/nginx/nginx-gateway-fabric:2.9.2` and `ghcr.io/nginx/nginx-gateway-fabric/nginx:2.9.2`.
- **Our release with the Gateway** (revision 17, 79 s): Gateway `Accepted` and `Programmed`, listener `http` with 2 attached routes, `ResolvedRefs` True; HTTPRoutes `frontend` and `api` `Accepted` and `ResolvedRefs`. Service `robofleet-nginx` `NodePort 80:30080`.
- **From the host, http://127.0.0.1:8080:** `/` 200 `text/html`; `/fleet/robot-1` 200; `/assets/nope.js` 404; `/api/v1/robots` without a token 401 `application/problem+json` (the backend, not `index.html`); `/health/ready` answers the dashboard's `index.html` (health not exposed). Admin login (password piped from the Secret, never printed): a token; `GET /api/v1/robots` 5 robots `rbt-sim-amr-0001` to `0005`; `GET /api/v1/robots/live` 5 robots `ONLINE`.
- **Login limit:** after a quiet minute, 6 failed logins of a made-up account in a row: 5 × 401 then `429` `Retry-After: 60`. The backend logged `remoteAddress` `10.244.0.120` (the data plane pod) for every request.
- **Client address through the kind port mapping** (a temporary NodePort Service, deleted after the test): with `externalTrafficPolicy: Local` (NGF's default) the pod saw `172.26.0.1`, the Docker network's gateway; with `Cluster`, `10.244.0.1` (SNAT).
- **Hardening of NGF's pods** (chart defaults): control plane and data plane (and its init container) run as uid 101, `runAsNonRoot`, read-only root filesystem, `allowPrivilegeEscalation: false`, all capabilities dropped, `RuntimeDefault` seccomp. Nothing runs as root. The data plane sets the namespaced sysctl `net.ipv4.ip_unprivileged_port_start=0` (to listen on 80 without a capability), and both pods mount a ServiceAccount token (the control plane watches the API; why the data plane needs one was not checked: a K6 review item).
- **Measured memory** (`crictl stats`): frontend 7.8 MB (limit 64 MiB); NGF control plane 32 MB idle, 31 MB after load; data plane (nginx + nginx-agent) 33 MB idle, **35 MB after 2,000 requests, 40 in parallel**. Limits set from that: 48 MiB request, 128 MiB limit each. Node container 2.85 GiB before K5, 3.17 to 3.37 GiB with the frontend and NGF.
- nginx starts 8 workers in the frontend and in the data plane: `worker_processes auto` counts the node's 8 CPUs, not the CPU limit.

What it teaches: a stateless Deployment with no configuration, a read-only root filesystem with an `emptyDir`, CRDs (an API added to the cluster), installing a third-party chart from an OCI registry, GatewayClass / Gateway / HTTPRoute and their status conditions, a controller that creates objects for you (the data plane), NodePort, why the client address is lost behind NAT, and keeping a chart installable when an optional API is missing (a feature flag around CRD-based objects).

## Step K6: the fleet agent and NetworkPolicies (not enforced here)

The dashboard's AI assistant runs in the cluster behind the Gateway's `/assistant` route. Templates: `robofleet/templates/fleet-agent/`; values: `apps.fleetAgent` in `values.yaml`.

| Object | What it is, and why |
|---|---|
| **Deployment** `fleet-agent` | The Strands agent (ADR-0017), image `robofleet/fleet-agent:dev`. **1 replica, `strategy: Recreate`**, not a value: its memory volume is ReadWriteOnce and its per-user locks and rate limits live in one process (ADR-0021 decision 8). Recreate stops the old pod before the new one mounts the volume; the assistant is down for that restart (measured: Ready again 20 s after a `kubectl delete pod`) |
| **PersistentVolumeClaim** `fleet-agent-memory` (256Mi) | The conversation memory (ADR-0019), mounted at `FLEET_AGENT_MEMORY_DIR=/var/lib/fleet-agent/memory`, pending maintenance proposals included (ADR-0020). `fsGroup: 10001`. `helm.sh/resource-policy: keep`: `helm uninstall` leaves it, like the stores' claims. A file written there survived deleting the pod (checked). **Privacy:** it holds every user's conversations and pending proposals, unencrypted in a folder of the node container (local-path), and they stay after `helm uninstall` until you delete the claim (`kubectl delete pvc fleet-agent-memory -n robofleet`) |
| **Service** `fleet-agent:8100` | The target of the `/assistant` HTTPRoute. Its `/health` is not routed |
| **ConfigMap** `fleet-agent-config` | `FLEET_AGENT_IN_CLUSTER=true`, the backend URL `http://backend.<namespace>.svc.cluster.local.:3000` (absolute, trailing dot), `kafka:19092`, model and region, the memory path, `AWS_EC2_METADATA_DISABLED=true`, `HOME=/tmp` |
| **HTTPRoute** `assistant` | `/assistant` → `fleet-agent:8100`, no prefix rewriting. Rendered only while `apps.fleetAgent.enabled` is true |
| **Secret** `robofleet-aws` (optional) | Short-lived AWS credentials, written by `scripts/k8s-aws-credentials.mjs`, never by the chart |

### Configuration and secrets

- **The in-cluster mode** (code change, ADR-0021 item 1): `FLEET_AGENT_IN_CLUSTER=true` makes the agent bind `0.0.0.0` and accept plain `http` to the backend and a MongoDB URL without TLS for a Service's absolute name only (`<service>.<namespace>.svc.cluster.local.`), and only inside a pod (`KUBERNETES_SERVICE_HOST`). The same rule as the simulator's (step K4); details and tests in `services/fleet-agent/README.md`. The pod also sets `dnsConfig` `ndots:1`. **A `security-reviewer` item.**
- **Database and MongoDB URLs** are built by Kubernetes from the Secret, as for the Jobs: `FLEET_AGENT_DATABASE_URL` (role `fleet_agent_reader`), `FLEET_AGENT_WORK_ORDER_DATABASE_URL` (INSERT-only `fleet_agent_work_order_writer`) and `FLEET_AGENT_MONGO_MCP_URL` (user `fleet_agent_mcp_reader`, host `mongo.<namespace>.svc.cluster.local.`, `directConnection=true`: this one standalone node, never other hosts a replica set configuration could announce). The pod spec keeps the literal `$(...)`.
- **Hardening from the security review:** the backend HTTP client ignores proxy and `.netrc` settings from the environment (`trust_env=False`); URLs must be ASCII before any host check (`str.lower()` turns the Kelvin sign U+212A into `k`); MongoDB URLs that turn TLS checks off (`tlsInsecure`, `tlsAllowInvalidCertificates`, `tlsAllowInvalidHostnames`) are refused.
- **Checked inside the pod, through the agent's own settings and adapters** (counts only, no value printed): the PostgreSQL reader read 2 maintenance rows; the Kafka reader read 91 telemetry samples of one robot; the MongoDB MCP server (the Node.js child) answered `count` on `incident_notes` with 6 documents, so the trailing-dot host works for the Node driver too. The startup log lists 10 tools: the 6 built-in ones, `mongo_find`, `mongo_count`, `mongo_collection-schema` and `propose_maintenance`; `llm_configured: false`.

### AWS credentials: short-lived only (owner's approval needed)

Run with real credentials on 2026-12-27, with the owner's approval: temporary credentials of one hour, limited to Nova Lite by a policy in the shape below, and three real Bedrock answers through the Gateway. Before that, the script and its checks were tested with a fake `aws` program (below).

```bash
aws sso login --profile <profile>                             # if the profile uses SSO
node scripts/k8s-aws-credentials.mjs --profile <profile> --dry-run   # checks them, writes nothing
node scripts/k8s-aws-credentials.mjs --profile <profile>
kubectl rollout restart deployment/fleet-agent -n robofleet   # the agent reads them only at start
kubectl get secret robofleet-aws -n robofleet -o jsonpath='{.metadata.annotations.robofleet\.dev/expires-at}'
```

- It runs `aws configure export-credentials --profile <profile> --format process` (AWS CLI v2; the process format of the AWS SDKs: `Version`, `AccessKeyId`, `SecretAccessKey`, `SessionToken`, `Expiration`).
- **Temporary credentials only:** the access key id must start with `ASIA` (an allow-list: `AKIA`, an IAM user's long-lived key, and anything else are refused), with a `SessionToken` and an `Expiration`. Already expired credentials are refused; under 15 minutes left gives a warning.
- It prints the identity they belong to (`aws sts get-caller-identity`: an ARN, not a secret; a failure is only a warning) so a too-powerful profile shows.
- It writes `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` and `AWS_SESSION_TOKEN` (the names boto3 reads) into `robofleet-aws`, on stdin with a server-side apply, never printing them, plus the annotations `robofleet.dev/expires-at` and `robofleet.dev/aws-profile`. Only kind contexts, unless `--allow-any-context`. `--namespace` and `--name` must be RFC 1123 names, and it refuses to overwrite a Secret of that name it did not create (another label or field manager).
- The region is not in the Secret: it is `apps.fleetAgent.awsRegion` (`FLEET_AGENT_AWS_REGION`, `us-east-1`), the variable the agent reads.
- The Deployment reads exactly those three keys, each `secretKeyRef` with `optional: true` (not `envFrom` on the whole Secret, so an extra key such as `AWS_ENDPOINT_URL` or `HTTPS_PROXY` never reaches the agent): without the Secret the agent starts and chat answers 503.

**Use a least-privilege profile** made for the agent only (an SSO permission set or an assumable role), never an administrator profile: these credentials sit in the cluster, base64 only, until they expire. Strands' `BedrockModel` calls `Converse` and `ConverseStream` (strands 1.69.0, `models/bedrock.py`), which need `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` (AWS docs, "Inference using Converse API"). For a system-defined inference profile, AWS requires the permission on the profile **and** on the foundation model in each Region the profile routes to (AWS docs, "Prerequisites for inference profiles"). A policy in that shape, for Nova Lite and Nova Micro called from `us-east-1` (replace `<account>`; the Regions behind the `us.` profiles are matched by `us-*` here, narrow them to the profile's list if you prefer; the Nova Lite part was used on 2026-12-27):

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": [
        "arn:aws:bedrock:us-east-1:<account>:inference-profile/us.amazon.nova-lite-v1:0",
        "arn:aws:bedrock:us-east-1:<account>:inference-profile/us.amazon.nova-micro-v1:0"
      ]
    },
    {
      "Effect": "Allow",
      "Action": ["bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"],
      "Resource": [
        "arn:aws:bedrock:us-*::foundation-model/amazon.nova-lite-v1:0",
        "arn:aws:bedrock:us-*::foundation-model/amazon.nova-micro-v1:0"
      ],
      "Condition": {
        "StringLike": {
          "bedrock:InferenceProfileArn": [
            "arn:aws:bedrock:us-east-1:<account>:inference-profile/us.amazon.nova-lite-v1:0",
            "arn:aws:bedrock:us-east-1:<account>:inference-profile/us.amazon.nova-micro-v1:0"
          ]
        }
      }
    }
  ]
}
```
- **They expire** (typically within hours; the SSO session or role duration). Then Bedrock calls fail and chat answers 503 until you run the script again and restart the agent. The agent checks for credentials only at startup, and a Secret change never reaches a running pod's environment, hence the restart.
- On a cloud cluster this is replaced by the provider's workload identity (EKS Pod Identity), never keys.

Tested with a fake `aws` and `kubectl` on `PATH` in a `node:24-alpine` container (no real AWS, no cluster write): temporary credentials → the caller ARN printed, then the Secret manifest with the three keys and the expiry annotation, exit 0 (also over a Secret the script made before); 5 minutes left → warning, exit 0; a failing `sts get-caller-identity` → warning, exit 0; `--dry-run` → nothing written; expired, `AKIA...`, another key prefix, no session token or expiry, unparsable output, a failing CLI, a non-kind context, a missing or odd `--profile`, a non-RFC 1123 `--namespace` or `--name`, an existing Secret made by someone else → refused, exit 1. No fake credential value appeared in any output.

### The request timeout through the Gateway

The agent answers within its own 30 s deadline (`OVERALL_TIMEOUT_S`, then a 504 problem of its own). NGINX Gateway Fabric 2.9.2 does **not** support the HTTPRoute `rules[].timeouts` field: its route validation marks it `Forbidden` (`internal/controller/state/graph/httproute.go` at tag v2.9.2). Its nginx sets no `proxy_read_timeout` (checked with `nginx -T` in the data plane), so nginx's default of 60 s applies, above the agent's 30 s. Nothing is configured. A longer agent deadline would need NGF's own `ProxySettingsPolicy` (an NGF CRD, installed with its chart).

**Live progress streaming (ADR-0023, Proposed).** `POST /assistant/v1/chat/stream` answers `text/event-stream` through the same `/assistant` route; no chart change. The agent sends `X-Accel-Buffering: no` and `Cache-Control: no-cache, no-transform`, and a `: ping` every 15 s as a keep-alive. The 30 s deadline stays under the 60 s default `proxy_read_timeout`. **Not verified in kind yet:** that `nginx -T` shows no `proxy_ignore_headers X-Accel-Buffering` and no gzip for `text/event-stream`, and that a timed client sees the tool events before `final`.

### NetworkPolicies: in the chart, not enforced on this cluster

ADR-0021 makes NetworkPolicies replace the loopback control, starting with a test that the cluster enforces them. **The test failed** (below). The owner chose **option 3 on 2026-12-17**: write the policies anyway, so a cluster that enforces them applies them, and state plainly that this one does not. Their status:

- **Implemented:** 15 NetworkPolicy objects in the chart (`robofleet/templates/networkpolicies/`, on by default, `networkPolicies.enabled`), accepted by the API server (`kubectl get networkpolicy -n robofleet`).
- **Not enforced on this laptop:** kindnet applies none of them. Measured after the upgrade that added them: from the telemetry worker pod, TCP connections to `backend:3000`, `postgres:5432` and `mongo:27017` (all three denied by the policies) still **connected**.
- **Untested for effect:** no cluster here enforces them, so no packet has ever been blocked by them. The only check is static: a one-off script (not kept in the repo) evaluated the `helm template` output against the flow table below (19 allowed flows allowed, 18 flows that must be denied denied, 0 failures). That proves the selectors, ports and both sides agree with the table, not that a network plugin does what the table says.

**The policies** (`networkPolicies` in `values.yaml`):

- `robofleet-default-deny`: every pod with the release's `app.kubernetes.io/name` and `app.kubernetes.io/instance` labels (stores, setup Jobs, apps) gets no ingress and no egress, except what the policies below allow (policies add up). The Gateway's data plane `robofleet-nginx` carries other labels (`app.kubernetes.io/name=robofleet-nginx`, created by NGF), so it is **not** selected: it is not ours and must keep talking to its control plane in `nginx-gateway`. It appears only as a peer, through `networkPolicies.gatewayDataPlaneLabels` (`gateway.networking.k8s.io/gateway-name: robofleet`, the label NGF 2.9.2 puts on it; checked with `kubectl get pods --show-labels`).
- `robofleet-allow-dns`: every pod of the release may reach UDP and TCP 53 on the pods labelled `k8s-app=kube-dns` **in** `kube-system` (one peer with both selectors, so they AND).
- One policy per app (`robofleet-backend`, `-frontend`, `-fleet-agent`, `-simulator`, `-telemetry-worker`), per store (`-postgres`, `-redis`, `-mongo`, `-kafka`) and per setup Job (`robofleet-job-<name>`). The four Jobs share `component=setup-job`, so each is selected by its own `robofleet.dev/job` label. Each policy has both sides: what the pod may send (egress) and who may reach it (ingress). Ingress rules use the containers' port names; egress rules use the port numbers (the store ports are literals in the StatefulSets, so they are listed once in `_helpers.tpl`, `robofleet.npStorePort`).

**Allowed flows** (everything else is denied, DNS aside):

| From | To | Port | Why |
|---|---|---|---|
| Gateway data plane (`robofleet-nginx`) | frontend | 8080 | `/` (only while `gateway.enabled`) |
| Gateway data plane | backend | 3000 | `/api` |
| Gateway data plane | fleet-agent | 8100 | `/assistant` |
| simulator (and its init container) | backend | 3000 | login, robot registration |
| simulator | kafka | 19092 | telemetry |
| telemetry-worker | kafka | 19092 | consume telemetry |
| telemetry-worker | redis | 6379 | write `live:v1` |
| telemetry-worker (Phase 2 step H2) | mongo | 27017 | insert into `telemetry.samples` (as `telemetry_writer`) |
| backend | postgres | 5432 | its store (Prisma) |
| backend | redis | 6379 | read `live:v1` (no Kafka: its ConfigMap has none) |
| fleet-agent | backend | 3000 | the fleet tools, with the caller's token |
| fleet-agent | postgres | 5432 | read-only reader and work-order writer roles |
| fleet-agent | mongo | 27017 | its MongoDB MCP child |
| fleet-agent | kafka | 19092 | telemetry reader |
| fleet-agent | public IPv4 addresses (private, link-local and shared ranges excluded) | 443 | Amazon Bedrock (and the credentials' STS/SSO endpoints) |
| kafka-topics Job | kafka | 19092 | create topics |
| backend-migrate Job | postgres | 5432 | migrations and seed |
| fleet-agent-db Job | postgres | 5432 | schema, rows, reader role |
| fleet-agent-mongo-db Job | mongo | 27017 | collections, reader user |
| telemetry-mongo-db Job (Phase 2 step H1) | mongo | 27017 | time-series collection, writer user |
| kafka | kafka (itself) | 19092, 29093 | its KRaft controller in the same process, reached at its own pod name |
| every pod of the release | `kube-system` `k8s-app=kube-dns` | 53 UDP/TCP | DNS |

Nothing may reach the simulator, the telemetry worker or the Jobs; the frontend and the stores may send nothing but DNS. Kafka clients bootstrap on the `kafka` Service, then follow the advertised `kafka-0.kafka-headless:19092`, the same pod and port, so one rule covers both hops.

**Assumptions and limits, written down because they cannot be tested here:**

- **443 to public addresses only:** core NetworkPolicy has no domain names, so "only Bedrock" cannot be written. The rule is TCP 443 to `0.0.0.0/0` except every private, link-local and shared range: `10.0.0.0/8` (kind's pod and Service ranges included), `172.16.0.0/12` (the kind node and Docker network), `192.168.0.0/16` (the Docker Desktop host, the owner's LAN), `169.254.0.0/16` (cloud metadata) and `100.64.0.0/10` (`networkPolicies.externalHttps`; changed after the security review, which found that excluding only kind's two ranges let the agent reach the LAN and the host on 443). A cluster that reaches Bedrock through a VPC interface endpoint (a private IP) needs one extra, explicit allow. IPv4 only, as the kind cluster. `externalHttps: null` removes the way out (chat then fails at Bedrock).
- **Probes:** the kubelet's HTTP and TCP probes come from the node, not from a pod. Calico and Cilium allow node-to-local-pod traffic by default, so no rule is written for them. Not verified.
- **Hook order:** the policies are ordinary release objects, not hooks. On a fresh install the post-install Jobs start after they exist; on an upgrade the pre-upgrade Jobs run **before** that upgrade's policies are applied (they see the previous revision's policies, or none on the upgrade that first adds them). Failure mode on an enforcing plugin: an upgrade that adds a setup Job, or points a Job at another store, fails, because its pod runs under the default deny with no allow rule yet (backoff, then the hook fails). The fix would be to make the Job policies hooks themselves, with a lower weight; not done.
- **Kafka has no authentication** (PLAINTEXT listeners, no SASL, no ACLs): every pod allowed on 19092 can produce to and consume from every topic, the fleet agent (which only needs to read) included. A NetworkPolicy cannot narrow that; SASL/SCRAM with per-client ACLs would. Follow-up, not done (security review of K6).
- **DNS:** the rule allows the `kube-dns` pods. A cluster with NodeLocal DNSCache (a link-local address on the node) needs another rule.
- **Labels:** the peers are label selectors in the release namespace, so a pod from another namespace cannot pose as one, but anyone allowed to create pods in `robofleet` can copy any label. The data-plane peer requires both NGF labels, the Job peers both `component=setup-job` and their `robofleet.dev/job`.
- **Other Gateway implementations** label their proxy differently: set `networkPolicies.gatewayDataPlaneLabels`. With `gateway.enabled: false`, nothing in the cluster may reach the frontend or the fleet agent, and only the simulator and the agent may reach the backend (`kubectl port-forward` goes through the kubelet and is normally not subject to NetworkPolicy; not verified).

**How to test them on a cluster that enforces NetworkPolicy** (not done; a new CNI on this laptop needs the owner's approval):

1. The same throwaway default-deny test as below must first show `redis-cli ping` **blocked**; otherwise nothing that follows means anything.
2. Install the chart, then check the allowed flows still work: all pods Ready, `/` 200 and `/api/v1/robots` 401 through the Gateway, `kubectl logs deploy/telemetry-worker` shows commits, `/api/v1/robots/live` shows poses moving, the four Jobs `Complete` on an upgrade.
3. Check the denied ones: from a throwaway pod without the release's labels (`kubectl run np-test --rm -it --image=busybox:1.37 -n robofleet -- sh`), `nc -zv -w 3 backend 3000` and `nc -zv -w 3 postgres 5432` must time out; from the telemetry worker, the Python `socket.connect` to `backend:3000` used above must time out; from the fleet agent, `redis:6379` must time out and `bedrock-runtime.us-east-1.amazonaws.com:443` must connect.
4. Then ask the `security-reviewer` to look at the result (ADR-0021 acceptance criterion 4).

**What this means today:** the policies change nothing on this laptop. Any pod in the cluster can reach `backend:3000`, `fleet-agent:8100`, PostgreSQL, MongoDB, Kafka and Redis, and the agent can reach anything, including the internet and the LAN on any port. The tokens, the simulator's login and the agent's MongoDB reader password cross the pod network in clear text. Only our own pods run in the cluster, and the Gateway listens on 127.0.0.1 only, so the exposure is to a compromised pod of the cluster, not to the LAN. The K4 review's open item (anyone can reach `backend:3000`) is **closed in the chart, open on this cluster**.

**The enforcement test** (2026-12-17, before the decision):

1. In a throwaway namespace (deleted after the test), a Redis server pod and a client pod (`redis:8.12.0-alpine`, non-root): `redis-cli ping` answered `PONG`.
2. After a default-deny **ingress** policy (`podSelector: {}`): still `PONG`, also 20 s later.
3. After a default-deny **egress** policy too: still `PONG`, and DNS still resolved.
4. **Cause:** kindnet (`kindest/kindnetd:v20260820-69b56db7`) logs `syncing nftables rules ... netlink receive: operation not supported` every second, about 5,300 times since the cluster was created: its nftables sync has never worked here. The node kernel is Docker Desktop's `5.15.167.4-microsoft-standard-WSL2`, built with `# CONFIG_NFT_QUEUE is not set`. kindnet's policies come from kube-network-policies, which sends the first packet of a connection to user space through an nftables `queue` (NFQUEUE) rule ([architecture](https://kube-network-policies.sigs.k8s.io/docs/concepts/architecture/)); without `nft_queue` that rule cannot be loaded. The link between the missing option and the error is the likely cause, not proven line by line.

**The options the owner had** (option 3 taken on 2026-12-17; the other two stay possible later):

| Option | Cost |
|---|---|
| Calico as the cluster's CNI (ADR-0021's stated fallback) | Recreate the cluster with kind's `disableDefaultCNI: true` (the data is lost unless backed up), install Calico from its official manifests or its tigera-operator chart (ADR-0021 excludes operators; which install fits is not checked against Calico's docs), more memory (not measured; to measure before deciding); whether Calico's own dataplane works on this WSL2 kernel is not checked either |
| A WSL2 kernel with `CONFIG_NFT_QUEUE` (a custom kernel, or a later Docker Desktop / WSL kernel that enables it; not checked) | A system change on the laptop; affects every WSL distribution |
| **3 (taken).** Accept unenforced policies on the laptop, document it, and still write the policies so a cloud cluster enforces them | Policies that cannot be tested here; the ADR's acceptance criterion 4 stays unmet |

The K4 review note on the stores is done: the four store pods now set `automountServiceAccountToken: false` (checked: no API token mounted). The change rolled the four stores once; the simulator restarted twice in the same minute (`Kafka metadata request failed ... Connection refused`, exit 1) while Kafka came back, then ran without restarts.

### Commands

```bash
docker build -f services/fleet-agent/Dockerfile -t robofleet/fleet-agent:dev .     # the code changed in K6
kind load docker-image robofleet/fleet-agent:dev --name robofleet
node scripts/k8s-secrets.mjs                       # nothing new in K6: "Nothing to change."
helm upgrade --install robofleet infrastructure/helm/robofleet \
  -f infrastructure/helm/robofleet/values-kind.yaml -n robofleet --timeout 12m
kubectl rollout status deployment/fleet-agent -n robofleet
kubectl logs deploy/fleet-agent -n robofleet | grep -E 'mcp server started|fleet agent ready'
# With TOKEN from the login recipe of step K4 (through http://127.0.0.1:8080):
curl -s -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  --data '{"message":"How many robots are online?"}' http://127.0.0.1:8080/assistant/v1/chat
```

### Verified on 2026-12-17

- `helm lint` (kind values and default values): 0 failures. With `apps.fleetAgent.enabled=false` the chart renders 2 HTTPRoutes (no `/assistant`).
- **Upgrade of the K5 release (revision 18, chart 0.6.0):** `helm upgrade` completed in 66 s; the four hook Jobs `Complete` again. Every app rolled: `checksum/config` hashes the rendered ConfigMap, labels included, so a chart version bump restarts every app (existing K4 behaviour). The fleet agent became Ready, uid 10001, read-only root filesystem, no API token; its log: `host 0.0.0.0`, `in_cluster: true`, `mcp server started` with the 3 `mongo_` tools after 18 s (CPU contention during the rollout), `no AWS credentials found: chat requests will answer 503`.
- **Through the Gateway (http://127.0.0.1:8080):** HTTPRoute `assistant` `Accepted` and `ResolvedRefs`. Admin login once (password piped from the Secret, never printed); `POST /assistant/v1/chat` with that token: **503 `application/problem+json`** `"The assistant is unavailable."` from the agent itself, in 0.2 to 0.5 s (not a 502 or 504 from nginx); the agent logged `outcome: llm_not_configured`, `stage: guardrail`, which comes after the backend accepted the token, so the agent reaches the backend at its trailing-dot URL. A made-up token: 401 `token_refused` (the backend's answer). Without a token: 401 problem. `/health` answers the dashboard's `index.html` (not routed). `/api/v1/robots/live`: 5 robots `ONLINE`, poses changing between two reads 5 s apart.
- **Self-healing:** `kubectl delete` of the agent pod: the new pod was Ready 20 s later, with the MongoDB tools, and a marker file on the memory volume was still there.
- **After the security-review fixes (revision 19):** the four Jobs `Complete`, the new agent pod Ready with the 3 `mongo_` tools; the pod's MongoDB URL has `directConnection=true` and no `AWS_*` credential variable (only `AWS_EC2_METADATA_DISABLED`); in-pod probes: PostgreSQL reader 2 rows, Kafka 120 samples, MongoDB MCP `count` 6 documents; chat through the Gateway with a valid token: 503 `application/problem+json`, logged `outcome: llm_not_configured`.
- **NetworkPolicies (revision 20, chart 0.7.0):** `helm lint` 0 failures (kind and default values); `helm template` renders 15 NetworkPolicies with the kind values and with the defaults, 0 with `networkPolicies.enabled=false`, no 443 rule with `networkPolicies.externalHttps=null`. The static flow check passed (19 allowed, 18 denied, 0 failures). `helm upgrade` succeeded (revision 20); the four hook Jobs `Complete` again; every Deployment rolled out and every pod was Ready; `kubectl get networkpolicy -n robofleet` lists the 15. Through the Gateway: `/` 200, `/api/v1/robots` 401, `POST /assistant/v1/chat` without a token 401. From the telemetry worker, `backend:3000`, `postgres:5432` and `mongo:27017` still connect: **not enforced**, as expected.
- **Not verified (needs the owner's approval):** a real chat answer from Bedrock, the `mongo_` and proposal tools used by the model, and the credential refresh with real credentials.

### Measured memory (2026-12-17, compose stopped)

- Node container (`docker stats robofleet-control-plane`): **2.93 GiB before K6** (K5 stack), **3.23 to 3.37 GiB with the fleet agent** (three reads 5 s apart, 30 s after the rollout).
- Per container (`crictl stats`, working set): fleet agent **198 MB** idle (Python plus its Node.js MCP child; limit 768Mi, request 256Mi; its peak during a real chat is not measured), Kafka 482 MB, MongoDB 388 MB, backend 118 MB, worker 43 MB, simulator 42 MB, PostgreSQL 32 MB, Redis 12 MB, frontend 8 MB, NGF data plane 42 MB and control plane 37 MB; Kubernetes itself (API server 588 MB, etcd 96 MB, controller manager 86 MB, scheduler, CoreDNS, kube-proxy, kindnet, local-path) about 0.9 GB. **2.31 GB in all containers.**
- `kube-controller-manager` and `kube-scheduler` show 40+ restarts over the cluster's 10 hours (their leader-election lease timing out under CPU contention); not investigated further.

What it teaches: an app with state in a Deployment (one replica, `Recreate`, a volume claim of its own, `fsGroup`), optional Secrets and credentials that expire, why a Secret change needs a restart, a third-party implementation's limits (no HTTPRoute timeouts in NGF 2.9.2), and why a NetworkPolicy is only an API object until the network plugin enforces it (default deny plus allow rules on both sides of each flow, DNS egress, ipBlock limits, selecting a third-party pod as a peer without owning it).

## Phase 2 step H1: the telemetry history store

> **Status: Implemented in the chart (2026-12-17), running in the kind cluster since 2026-12-27 (the setup Job completed).** `helm lint` (default and kind values) and `helm template` pass; the command itself is Testcontainers-tested against `mongo:8.0.40`, and a scratch build of the worker image runs it (uid 10001, read-only root filesystem: exit 2, "TELEMETRY_MONGO_ADMIN_URL is not set", pymongo 4.20.3 present).

- **New hook Job `telemetry-mongo-db`, weight 40** (after the fleet agent's MongoDB setup, 30): the worker image runs `robofleet-telemetry-worker-db` as the store's root user, after the same `wait-for-mongo` init container as `fleet-agent-mongo-db`. It creates the `telemetry` database's time-series collection `samples`, the custom role `telemetry_samples_writer` (`insert` on `telemetry.samples`, nothing else) and the user `telemetry_writer`, and resets that user's password from the Secret on every run. Idempotent: a re-run changes nothing, a new `jobs.telemetryMongoDb.ttlSeconds` is applied in place. Details: [the worker README](../../services/telemetry-worker/README.md#history-store-setup-phase-2-step-h1).
- **Secret:** new key `telemetry-mongo-writer-password`, generated by `node scripts/k8s-secrets.mjs` (never printed). It is not a store key, so it can be added while the volumes exist. Run the script **before** `helm upgrade`: without the key the Job's pod waits in `CreateContainerConfigError` until its deadline.
- **Image:** the console script is new, and the pre-upgrade hook runs before anything else, so rebuild and load the worker image first:

  ```bash
  docker build -f services/telemetry-worker/Dockerfile -t robofleet/telemetry-worker:dev .
  kind load docker-image robofleet/telemetry-worker:dev --name robofleet
  node scripts/k8s-secrets.mjs
  helm upgrade robofleet infrastructure/helm/robofleet -n robofleet -f infrastructure/helm/robofleet/values-kind.yaml --timeout 15m
  ```

- **NetworkPolicies:** `robofleet-job-telemetry-mongo-db` (egress to `mongo:27017` only) and one more ingress peer in `robofleet-mongo`; 16 policies rendered (was 15), 20 allowed flows in the table (was 19). Not enforced on this laptop (see K6). **The K6 static flow check was not re-run** (its one-off script is not in the repository); instead the rendered output was read by hand: the Job's pod labels (`app.kubernetes.io/component: setup-job`, `robofleet.dev/job: telemetry-mongo-db`) match both the podSelector of `robofleet-job-telemetry-mongo-db` and the new `npJobPeer` in `robofleet-mongo`, on port 27017 / `mongo`. The hook-order limit of K6 applies: on an enforcing plugin, the first upgrade that adds this Job would run it before its allow rule exists.
- **Chart version 0.8.0.** As noted in K5, `checksum/config` hashes each rendered ConfigMap, labels included, so this version bump **restarts every app** on the next `helm upgrade`.
- **One mongod, two owners:** isolation is by database and user, not by process (a noisy writer can slow the fleet agent's reads); accepted on a laptop, noted for Phase 8.

## Phase 2 step H2: the worker writes the telemetry history

> **Status: Implemented in the chart (2026-12-17), running in the kind cluster since 2026-12-27 (the history is written).** `helm lint` (kind and default values) and `helm template` pass; the worker code is unit- and Testcontainers-tested (see [its README](../../services/telemetry-worker/README.md)). The worker's own memory was not re-measured, and no NetworkPolicy is enforced here (K6).

- **ConfigMap `telemetry-worker-config`:** `TELEMETRY_MONGO_URL=mongodb://mongo:27017` (no credentials, from `connections:`), `TELEMETRY_BATCH_MAX_RECORDS` (`apps.telemetryWorker.batchMaxRecords`, 500) and `TELEMETRY_BATCH_MAX_WAIT_MS` (`batchMaxWaitMs`, 200) and `TELEMETRY_MAX_RECORD_BYTES` (`maxRecordBytes`, 65536: a larger record or encoded document is invalid).
- **Deployment:** `TELEMETRY_MONGO_WRITER_PASSWORD` from the Secret key `telemetry-mongo-writer-password`, the one the H1 hook Job sets as `telemetry_writer`'s password. No new key: run `node scripts/k8s-secrets.mjs` only if H1's key is missing.
- **First install:** the worker pod starts before the `post-install` Job `telemetry-mongo-db` has created its user, so its start-up check fails (exit 1) and the kubelet restarts it with back-off until the Job is done (the backend waits on its migrations in the same way). **Upgrades:** the hook is `pre-upgrade`, so the user exists before the new worker rolls out.
- **NetworkPolicies:** worker egress to `mongo:27017` (`robofleet-telemetry-worker`) and the worker as one more ingress peer of `robofleet-mongo`. Still 16 policies; 21 allowed flows in the table (was 20). The K6 static flow check was not re-run (its one-off script is not in the repository); the rendered output was checked by a short script instead: the worker's pod labels match the new peer of `robofleet-mongo`, on the port name `mongo` (the StatefulSet's 27017), and the worker's egress lists Kafka 19092, Redis 6379 and MongoDB 27017.
- **Liveness re-checked:** the batch deadline (150 s) is counted from the start of the batch, so it includes the MongoDB insert and its retries; the worst gap between two beats stays about 206 s (150 s plus one 56 s retry chain), so `healthMaxAgeSeconds.liveness` stays **240 s**.
- **SIGTERM:** the worker goes on with the batch in hand (its documents are already written; the rest is Redis writes of about a millisecond each) for at most 10 s, or abandons it at once during a store backoff, then commits and closes. Worst case: 10 s + one store call in flight (5 s timeout) + the commit and the closes, inside `terminationGracePeriodSeconds: 30`, even with a slow but answering Redis (unit-tested with a fake clock; not run in the cluster).
- **Chart version:** still 0.8.0 (H1's bump is not released yet). The changed ConfigMap restarts the worker on the next `helm upgrade` (`checksum/config`).
- **Image:** rebuild and `kind load` the worker image before the next `helm upgrade`, as for H1.

## Phase 2 step H4: the telemetry DLQ

> **Status: Implemented in the chart (2026-12-22), installed in the kind cluster on 2026-12-27; no bad record was sent there, so the DLQ is not tried in the cluster.** `helm lint` (kind values) and `helm template` pass; the worker's DLQ is unit- and Testcontainers-tested (see [its README](../../services/telemetry-worker/README.md#dlq-phase-2-step-h4)).

- **Topic:** `dlq.telemetry-ingest` in `jobs.kafkaTopics.topics` (1 partition, `retention.ms` 1,209,600,000 = 14 days, `cleanup.policy=delete`, `max.message.bytes` 1,100,000 so a 1 MiB original record plus the DLQ headers fits, `retention.bytes` 536,870,912 with 64 MiB segments so a flood of bad records cannot fill the 4Gi Kafka volume: the oldest letters go first), created by the `kafka-topics` hook Job like compose's `kafka-init`. `--if-not-exists`: an existing topic keeps its old config.
- **ConfigMap `telemetry-worker-config`:** `TELEMETRY_DLQ_TOPIC` (`apps.telemetryWorker.dlqTopic`). The worker exits 1 at startup if the topic is missing (the kubelet restarts it until the hook Job has run).
- **NetworkPolicies:** no new flow: the worker already has egress to Kafka 19092 (checked in the rendered output: `robofleet-telemetry-worker` egress lists Kafka 19092, Redis 6379, MongoDB 27017; still 16 policies).
- **Liveness:** the worst gap between two health beats is now about 217 s (the 150 s batch deadline plus one DLQ retry chain of about 67 s with the jitter), still under `healthMaxAgeSeconds.liveness` (240 s). A live write refused past the deadline rewinds instead of starting a DLQ chain, so the two chains never add up.
- **SIGTERM:** the DLQ producer is flushed in a worker thread for at most 5 s after the consumer closes (normally nothing is queued: every send waits for its reports). Worst case: the 10 s finish budget + one call in flight (5 s) + 5 s flush + the commit and the closes, inside `terminationGracePeriodSeconds: 30` (not measured in the cluster).
- **Chart version:** 0.9.0.
- **Image:** rebuild and `kind load` the worker image before the next `helm upgrade`.

## Phase 2 step H5: the liveness monitor

> **Status: Implemented in the chart (2026-12-23), installed in the kind cluster on 2026-12-27; ONLINE seen, STALE and OFFLINE not tried in the cluster.** `helm lint` (kind values) and `helm template` pass; the monitor is unit- and Testcontainers-tested (see [its README](../../services/telemetry-worker/README.md#liveness-stale-and-offline-phase-2-step-h5-adr-0022) and [ADR-0022](../../docs/architecture/adr/0022-liveness-monitor-and-lifecycle-events.md)). The dashboard showing robot 3 in red during its drop was **not** checked in kind.

- **ConfigMap `telemetry-worker-config`:** `LIVENESS_STALE_AFTER_S`, `LIVENESS_OFFLINE_AFTER_S`, `LIVENESS_FALLBACK_AFTER_S` from `apps.telemetryWorker.liveness` (`staleAfterSeconds: 3`, `offlineAfterSeconds: 10`, `fallbackAfterSeconds: 0`). The cluster's simulator runs in real time (`--real-time-factor 1`), so a fallback of 0 shows a stopped simulator: its robots turn STALE, then OFFLINE. The same happens during a simulator pod restart that takes longer than 3 s (termination, init container, registration): the fleet shows STALE/OFFLINE until the new run's heartbeats. Raising `fallbackAfterSeconds` above the restart gap avoids that, at the cost of a slower detection (an owner decision, see ADR-0022).
- **Deployment `telemetry-worker`: `strategy: Recreate`** (decision D6), replacing the K4 comment that called the default rolling update safe. The data side was safe, but the monitor judges with one instance's event-time watermark, and the rolling update briefly runs two workers in the group. Cost: a few seconds with no consumer during an upgrade, read back as lag.
- **NetworkPolicies:** no new flow: the monitor talks to Redis (6379) and Kafka (19092), which the worker already reaches (checked in the rendered output: `robofleet-telemetry-worker` egress lists Kafka 19092, Redis 6379, MongoDB 27017; still 16 policies).
- **Guards (security review L4):** the worker template fails the render when `apps.telemetryWorker.replicas` is not 1, or when a liveness value is not a whole number of seconds, `staleAfterSeconds` is outside 2 to 300, `offlineAfterSeconds` is not greater than it or above 3600, or `fallbackAfterSeconds` is above 3600 (the worker's own ranges, which would otherwise exit 2 in a crash loop).
- **Health budget:** re-checked with the monitor: the worst gap between health beats is about 222 s, under the 240 s liveness probe and the 300 s `max.poll.interval.ms` (a liveness round runs only after an iteration shorter than 1 s and lasts at most about 7 s). **Since 2026-12-29** one commit of at most 60 s is counted too (then the worker exits by itself, see [its README](../../services/telemetry-worker/README.md#when-the-kafka-client-is-stuck)): about 287 s. That is over 240 s, but the pod is restarted only at the third failure in a row, 30 s apart, so not before 300 s. No value changed; not tried in the cluster.
- **Chart version:** 0.10.0.
- **Image:** rebuild and `kind load` the worker image before the next `helm upgrade`.

## How the files fit

| File | Role |
|---|---|
| `infrastructure/kind/cluster.yaml` | The cluster: one node, its image pinned by digest, node port 30080 published on **127.0.0.1**:8080 only (for the Gateway, step K5) |
| `robofleet/Chart.yaml` | The chart's name and versions (`version` = the chart, `appVersion` = the platform) |
| `robofleet/values.yaml` | Default values; one section per component (`stores:` since K2; `images:`, `connections:`, `jobs:` since K3; `apps:` since K4; `gateway:` since K5; `apps.fleetAgent` and `networkPolicies:` since K6) |
| `robofleet/values-kind.yaml` | Only what differs on the laptop |
| `robofleet/templates/_helpers.tpl` | The labels every object carries, the selector labels of each component, the shared container security settings |
| `robofleet/templates/<store>/` | Step K2: one folder per store (`statefulset.yaml`, `services.yaml`) |
| `robofleet/templates/jobs/` | Step K3: the four setup Jobs (Helm hooks), plus `telemetry-mongo-db` since Phase 2 step H1; their shared settings are in `_helpers.tpl` |
| `robofleet/templates/backend/`, `telemetry-worker/`, `simulator/` | Step K4: one folder per app (`deployment.yaml`, `configmap.yaml`, and the backend's `service.yaml`); their shared pod settings are `robofleet.appPodSpec` in `_helpers.tpl` |
| `robofleet/templates/frontend/` | Step K5: the dashboard (`deployment.yaml`, `service.yaml`) |
| `robofleet/templates/gateway/` | Step K5: the Gateway and its HTTPRoutes, rendered only when `gateway.enabled` is true (`/assistant` since K6) |
| `robofleet/templates/fleet-agent/` | Step K6: the fleet agent (`deployment.yaml`, `configmap.yaml`, `service.yaml`, `pvc.yaml`) |
| `robofleet/templates/networkpolicies/` | Step K6: the NetworkPolicies (`default-deny.yaml`, `apps.yaml`, `stores.yaml`, `jobs.yaml`), on while `networkPolicies.enabled`; **not enforced on the laptop**. Their peer and port helpers are `robofleet.np*` in `_helpers.tpl` |
| `nginx-gateway-fabric/values-kind.yaml` | Step K5: our values for the third-party NGINX Gateway Fabric chart (node port, limits, telemetry off) |
| `scripts/k8s-secrets.mjs` | Creates the Secret with fresh values: store passwords, Kafka `CLUSTER_ID`, (K3) the seed and fleet agent role passwords, (K4) the backend's JWT signing key, and (H1) the `telemetry_writer` password (not part of the chart) |
| `scripts/k8s-aws-credentials.mjs` | Step K6: writes short-lived AWS credentials (never long-lived keys) into the `robofleet-aws` Secret for the fleet agent (not part of the chart; run only with the owner's approval) |
| `robofleet/templates/platform-info.yaml` | K0's only object: a ConfigMap saying what was installed |
| `robofleet/templates/NOTES.txt` | What Helm prints after an install |

## Changing the platform after it is deployed

Nothing is frozen. The loop for a new feature or a fix:

1. Change the code, test it as today (`pnpm verify`, PR, CI green, merge).
2. Build the new image with a new tag (step K1 adds the Dockerfiles; CI builds them).
3. Put the new tag in the values (or `--set images.backend.tag=...`) and run `helm upgrade`. Kubernetes replaces the pods one by one; the readiness probe keeps traffic on the old pod until the new one is ready.
4. Something is wrong: `helm rollback robofleet <previous revision>`.

**A cluster installed before chart 0.10.0** (Phase 2 step H5) needs one command before its next upgrade. Otherwise `helm upgrade` fails with `spec.strategy.rollingUpdate: Forbidden`: Kubernetes had filled in that default value, and Helm does not remove a field it never set (seen on 2026-12-27).

```bash
kubectl patch deployment telemetry-worker -n robofleet --type=merge \
  -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}'
```

A new component (for example the Phase 2 offline monitor) is a new folder under `templates/` and a new section in `values.yaml`, released the same way.
