# RoboFleet on Kubernetes (kind + Helm)

> **Status: steps K0 to K4 implemented** (2026-12-16): the local cluster, the container images, the four stores (PostgreSQL, Redis, MongoDB, Kafka) running in the cluster, the setup Jobs that prepare them (topics, migrations and seed, the fleet agent's databases), and the backend, telemetry worker and simulator as Deployments: live robots flow simulator → Kafka → worker → Redis → backend inside the cluster. The frontend, the Gateway and the fleet agent are not deployed yet; steps K5 and K6 add them ([plan](../../docs/roadmap/kubernetes-plan.md), [ADR-0021](../../docs/architecture/adr/0021-local-kubernetes-deployment.md)). This is a **production-like** setup on a laptop, not production: no backups, no TLS, no high availability.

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

Four one-off **Jobs** prepare the stores, as Helm **hooks**. Templates: `robofleet/templates/jobs/`; values: the `jobs:` section of `values.yaml` (`jobs.enabled: false` drops all four, `jobs.<name>.enabled: false` one of them).

| Order (hook weight) | Job | Image | What it does |
|---|---|---|---|
| 0 | `kafka-topics` | `apache/kafka:4.4.0` (the broker's) | Waits for the broker, then creates the topics of `jobs.kafkaTopics.topics` with `--if-not-exists`, exactly as the compose `kafka-init` service: `robot.telemetry.v1`, 3 partitions, RF 1, `retention.ms=86400000`, `cleanup.policy=delete` |
| 10 | `backend-migrate` | `robofleet/backend-migrate:dev` | The image's own command: `prisma migrate deploy`, then the seed (one user per role + `simulator@robofleet.local`), with `NODE_ENV=production` |
| 20 | `fleet-agent-db` | `robofleet/fleet-agent:dev` | `robofleet-fleet-agent-db`: schema `fleet_agent`, its migrations and FICTIONAL maintenance rows, the read-only role `fleet_agent_reader`, the INSERT-only role `fleet_agent_work_order_writer` |
| 30 | `fleet-agent-mongo-db` | `robofleet/fleet-agent:dev` | `robofleet-fleet-agent-mongo-db`: the `fleet_agent` collections (validators, unique keys), the FICTIONAL notes and reports, the user `fleet_agent_mcp_reader` (role `read`) |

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
| **Deployment** `telemetry-worker` | Consumes `robot.telemetry.v1` (group `telemetry-ingest`) into Redis `live:v1`. No Service: nothing calls it |
| **Deployment** `simulator` | `scenarios/warehouse-1.yaml --sink kafka --duration-s 86400 --real-time-factor 1`, 1 replica, `strategy: Recreate` (a rolling update would briefly run two simulators publishing the same robots) |
| **ConfigMap** `backend-config`, `telemetry-worker-config`, `simulator-config` | The non-secret settings, read with `envFrom` (ADR-0021 decision 6). Each pod template carries `checksum/config`, the hash of its ConfigMap: a ConfigMap change alone does not restart pods, a changed hash does, and only that app's |

### Configuration and secrets

- **Backend:** `NODE_ENV=production` (so the published `JWT_SECRET` is refused), `BACKEND_HOST=0.0.0.0` (already a setting: no code change), `BACKEND_PORT`, `LOG_LEVEL`, `REDIS_URL` in the ConfigMap; `DATABASE_URL` (built from `$(POSTGRES_PASSWORD)`, as the Jobs), `REDIS_PASSWORD` and `JWT_SECRET` from the Secret. That is every variable of `apps/backend/src/config/env.validation.ts`.
- **`backend-jwt-secret`**, a new key of `node scripts/k8s-secrets.mjs`: 48 random bytes (64 characters, above HS256's 256 bits). The script adds it to an existing Secret and keeps every other key (it is not a store key: a new value only logs everyone out). Run the script before `helm upgrade`, as for K3.
- **Worker:** `KAFKA_BOOTSTRAP_SERVERS=kafka:19092`, `TELEMETRY_GROUP_ID`, `REDIS_URL`, `WORKER_HEALTH_FILE=/tmp/...` (on an `emptyDir`), the commit settings; `REDIS_PASSWORD` from the Secret.
- **Simulator:** `SIM_IN_CLUSTER=true`, `SIM_API_BASE_URL=http://backend.<namespace>.svc.cluster.local.:3000` (absolute name, trailing dot), `SIM_API_EMAIL`, `KAFKA_BOOTSTRAP_SERVERS`; `SIM_API_PASSWORD` from `seed-simulator-password`.
- **`enableServiceLinks: false` on every app**, not only Kafka: the `backend` Service would inject `BACKEND_PORT=tcp://10.96.x.x:3000` into pods started after it, and the backend reads `BACKEND_PORT` as its own port and refuses to start.
- **The Jobs keep their inline addresses.** They are hooks: on an upgrade, `pre-upgrade` runs **before** the release's objects are applied, so on the first upgrade that adds the ConfigMaps they do not exist yet (the Job would wait in `CreateContainerConfigError` until its deadline), and later a Job would read the previous revision's values. The apps' ConfigMaps and the Jobs both render from `connections:` in `values.yaml`, the one source of truth.

### The simulator's in-cluster rule (code change, ADR-0021)

Outside a cluster the simulator refuses plain `http` to anything but the loopback: the service-account password is in the login body. With `SIM_IN_CLUSTER=true` (off by default, only the chart sets it), plain `http` is also accepted for exactly `<service>.<namespace>.svc.cluster.local.`, with **one trailing dot**, and only when `KUBERNETES_SERVICE_HOST` is set (the kubelet sets it in every container, `enableServiceLinks: false` included; checked). The dot makes the name absolute: without it the name has 4 dots, under the pods' default `ndots:5`, so the resolver first tries it with each search-list suffix appended, and a wildcard record in a search domain inherited from the host would receive the login. Relative names (`backend`, or the full name without its dot), IP addresses (a ClusterIP included), other cluster domains, look-alike suffixes, percent-encoded or non-ASCII names and ports outside 1-65535 are still refused; any value of the flag other than `true`/`false` is a configuration error. As defence in depth the simulator pod sets `dnsConfig` `ndots:1`. Tests: `robotics/python-simulator/tests/test_kafka_mode.py`. In the cluster the login crosses the pod network in clear text; the NetworkPolicies of step K6 are the control there. **A `security-reviewer` item.** A cluster domain other than `cluster.local` is refused by the code: the simulator would exit 2 with a clear message.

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

## How the files fit

| File | Role |
|---|---|
| `infrastructure/kind/cluster.yaml` | The cluster: one node, its image pinned by digest, node port 30080 published on **127.0.0.1**:8080 only (for the Gateway, step K5) |
| `robofleet/Chart.yaml` | The chart's name and versions (`version` = the chart, `appVersion` = the platform) |
| `robofleet/values.yaml` | Default values; one section per component (`stores:` since K2; `images:`, `connections:`, `jobs:` since K3; `apps:` since K4; `gateway:` since K5) |
| `robofleet/values-kind.yaml` | Only what differs on the laptop |
| `robofleet/templates/_helpers.tpl` | The labels every object carries, the selector labels of each component, the shared container security settings |
| `robofleet/templates/<store>/` | Step K2: one folder per store (`statefulset.yaml`, `services.yaml`) |
| `robofleet/templates/jobs/` | Step K3: the four setup Jobs (Helm hooks); their shared settings are in `_helpers.tpl` |
| `robofleet/templates/backend/`, `telemetry-worker/`, `simulator/` | Step K4: one folder per app (`deployment.yaml`, `configmap.yaml`, and the backend's `service.yaml`); their shared pod settings are `robofleet.appPodSpec` in `_helpers.tpl` |
| `robofleet/templates/frontend/` | Step K5: the dashboard (`deployment.yaml`, `service.yaml`) |
| `robofleet/templates/gateway/` | Step K5: the Gateway and its HTTPRoutes, rendered only when `gateway.enabled` is true |
| `nginx-gateway-fabric/values-kind.yaml` | Step K5: our values for the third-party NGINX Gateway Fabric chart (node port, limits, telemetry off) |
| `scripts/k8s-secrets.mjs` | Creates the Secret with fresh values: store passwords, Kafka `CLUSTER_ID`, (K3) the seed and fleet agent role passwords, and (K4) the backend's JWT signing key (not part of the chart) |
| `robofleet/templates/platform-info.yaml` | K0's only object: a ConfigMap saying what was installed |
| `robofleet/templates/NOTES.txt` | What Helm prints after an install |

## Changing the platform after it is deployed

Nothing is frozen. The loop for a new feature or a fix:

1. Change the code, test it as today (`pnpm verify`, PR, CI green, merge).
2. Build the new image with a new tag (step K1 adds the Dockerfiles; CI builds them).
3. Put the new tag in the values (or `--set images.backend.tag=...`) and run `helm upgrade`. Kubernetes replaces the pods one by one; the readiness probe keeps traffic on the old pod until the new one is ready.
4. Something is wrong: `helm rollback robofleet <previous revision>`.

A new component (for example the Phase 2 offline monitor) is a new folder under `templates/` and a new section in `values.yaml`, released the same way.
