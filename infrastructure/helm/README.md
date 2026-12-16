# RoboFleet on Kubernetes (kind + Helm)

> **Status: steps K0, K1 and K2 implemented** (2026-12-16): the local cluster, the container images, and the four stores (PostgreSQL, Redis, MongoDB, Kafka) running in the cluster. The apps are not deployed yet; steps K3 to K6 add them ([plan](../../docs/roadmap/kubernetes-plan.md), [ADR-0021](../../docs/architecture/adr/0021-local-kubernetes-deployment.md)). This is a **production-like** setup on a laptop, not production: no backups, no TLS, no high availability.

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

The images are pulled by the node from Docker Hub the first time (2 to 3 minutes each here). `kind load docker-image` failed for them on this machine with `ctr: content digest sha256:...: not found`; check the same command on the app images before step K3.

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

## How the files fit

| File | Role |
|---|---|
| `infrastructure/kind/cluster.yaml` | The cluster: one node, its image pinned by digest, node port 30080 published on **127.0.0.1**:8080 only (for the Gateway, step K5) |
| `robofleet/Chart.yaml` | The chart's name and versions (`version` = the chart, `appVersion` = the platform) |
| `robofleet/values.yaml` | Default values; one section per component (`stores:` since K2) |
| `robofleet/values-kind.yaml` | Only what differs on the laptop |
| `robofleet/templates/_helpers.tpl` | The labels every object carries, the selector labels of each component, the shared container security settings |
| `robofleet/templates/<store>/` | Step K2: one folder per store (`statefulset.yaml`, `services.yaml`) |
| `scripts/k8s-secrets.mjs` | Creates the stores' Secret with fresh values (not part of the chart) |
| `robofleet/templates/platform-info.yaml` | K0's only object: a ConfigMap saying what was installed |
| `robofleet/templates/NOTES.txt` | What Helm prints after an install |

## Changing the platform after it is deployed

Nothing is frozen. The loop for a new feature or a fix:

1. Change the code, test it as today (`pnpm verify`, PR, CI green, merge).
2. Build the new image with a new tag (step K1 adds the Dockerfiles; CI builds them).
3. Put the new tag in the values (or `--set backend.imageTag=...`) and run `helm upgrade`. Kubernetes replaces the pods one by one; the readiness probe keeps traffic on the old pod until the new one is ready.
4. Something is wrong: `helm rollback robofleet <previous revision>`.

A new component (for example the Phase 2 offline monitor) is a new folder under `templates/` and a new section in `values.yaml`, released the same way.
