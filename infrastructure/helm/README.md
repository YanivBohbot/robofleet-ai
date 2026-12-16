# RoboFleet on Kubernetes (kind + Helm)

> **Status: steps K0, K1, K2 and K3 implemented** (2026-12-16): the local cluster, the container images, the four stores (PostgreSQL, Redis, MongoDB, Kafka) running in the cluster, and the setup Jobs that prepare them (topics, migrations and seed, the fleet agent's databases). The apps are not deployed yet; steps K4 to K6 add them ([plan](../../docs/roadmap/kubernetes-plan.md), [ADR-0021](../../docs/architecture/adr/0021-local-kubernetes-deployment.md)). This is a **production-like** setup on a laptop, not production: no backups, no TLS, no high availability.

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

## How the files fit

| File | Role |
|---|---|
| `infrastructure/kind/cluster.yaml` | The cluster: one node, its image pinned by digest, node port 30080 published on **127.0.0.1**:8080 only (for the Gateway, step K5) |
| `robofleet/Chart.yaml` | The chart's name and versions (`version` = the chart, `appVersion` = the platform) |
| `robofleet/values.yaml` | Default values; one section per component (`stores:` since K2; `images:`, `connections:`, `jobs:` since K3) |
| `robofleet/values-kind.yaml` | Only what differs on the laptop |
| `robofleet/templates/_helpers.tpl` | The labels every object carries, the selector labels of each component, the shared container security settings |
| `robofleet/templates/<store>/` | Step K2: one folder per store (`statefulset.yaml`, `services.yaml`) |
| `robofleet/templates/jobs/` | Step K3: the four setup Jobs (Helm hooks); their shared settings are in `_helpers.tpl` |
| `scripts/k8s-secrets.mjs` | Creates the Secret with fresh values: store passwords, Kafka `CLUSTER_ID`, and (K3) the seed and fleet agent role passwords (not part of the chart) |
| `robofleet/templates/platform-info.yaml` | K0's only object: a ConfigMap saying what was installed |
| `robofleet/templates/NOTES.txt` | What Helm prints after an install |

## Changing the platform after it is deployed

Nothing is frozen. The loop for a new feature or a fix:

1. Change the code, test it as today (`pnpm verify`, PR, CI green, merge).
2. Build the new image with a new tag (step K1 adds the Dockerfiles; CI builds them).
3. Put the new tag in the values (or `--set backend.imageTag=...`) and run `helm upgrade`. Kubernetes replaces the pods one by one; the readiness probe keeps traffic on the old pod until the new one is ready.
4. Something is wrong: `helm rollback robofleet <previous revision>`.

A new component (for example the Phase 2 offline monitor) is a new folder under `templates/` and a new section in `values.yaml`, released the same way.
