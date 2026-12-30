# ADR-0021: Deploy the platform to a local Kubernetes cluster (kind), packaged as a Helm chart

- **Status:** Accepted (owner, 2026-12-16: PR #37 merged and step K0 started)
- **Date:** 2026-12-16
- **Implementation:** Phase 8 (subset; this ADR adds Kubernetes to that phase's scope), steps K0 to K6 of the [Kubernetes plan](../../roadmap/kubernetes-plan.md). K0 to K6 implemented (K6 on 2026-12-17, see "K6 notes" below). The K6 NetworkPolicies are in the chart but **not enforced on the laptop** and untested for effect (owner decision "option 3", 2026-12-17); real Bedrock answers were checked on 2026-12-27

## Context and problem

The platform works at its cut scope: simulator → Kafka → telemetry worker → Redis → backend → dashboard, plus the Strands fleet agent ([ADR-0017](0017-strands-agents-on-bedrock.md)). It runs as processes on the host, with the stores in Docker Compose. The owner wants to learn how a production deployment works, on Kubernetes, packaged with Helm.

What makes this hard today:

1. **No container images.** Dockerfiles, GHCR images and the CI stack smoke test were cut on 2026-12-09 ([roadmap](../../roadmap/implementation-roadmap.md)). Kubernetes only runs images.
2. **Some services refuse non-loopback addresses on purpose.**
   - The fleet agent binds `127.0.0.1` through a hard-coded constant (`main.py`).
   - It accepts a plain-HTTP backend URL only on loopback (`config/settings.py`; the URL checks are in `config/connection_urls.py` since 2026-12-24).
   - Its MongoDB MCP URL must name `127.0.0.1` or `::1`, or use TLS (ADR-0019).
   - The simulator refuses a plain-HTTP `SIM_API_BASE_URL` that is not loopback (`robofleet_simulator/config.py`).

   These are documented security controls, not accidents: they stop a token from crossing a network in clear text. Inside a cluster, pods talk over the pod network.
3. **Some state lives in one process.**
   - The backend's login throttle is in memory, keyed by client IP.
   - The fleet agent keeps its conversation memory in files (ADR-0019), and its per-user locks and rate limits in memory.
   - A second replica of either would split that state.
4. **The machine is small.** 16 GB of RAM, 4 cores, no cloud budget beyond Bedrock calls.

## Decision

1. **Cluster: [kind](https://kind.sigs.k8s.io/)** (Kubernetes in Docker), one node, on the host's Docker Desktop.
   - The kind version and the node image are pinned at step K0, after checking the release notes.
   - On 2026-12-16 the [kind releases page](https://github.com/kubernetes-sigs/kind/releases) shows v0.33.0 as the latest, with a Kubernetes 1.37.0 default node image, and asks to pin the image by its `@sha256` digest.
   - The cluster config is committed in `infrastructure/kind/`. Its port mapping sets `listenAddress: 127.0.0.1` explicitly; verify at K0 whether the default is `0.0.0.0`. Infra ports bind to 127.0.0.1 only (CLAUDE.md).
2. **Packaging: Helm 4** (owner decision, 2026-12-16).
   - The version is pinned at K0 after checking the release notes. On 2026-12-16 the latest found is v4.2.0, to verify. Helm 3 loses security support on 2027-02-10.
   - **Our own chart**, `infrastructure/helm/robofleet/`:
     - one template folder per component;
     - `values.yaml` for the defaults and `values-kind.yaml` for the laptop.
     - Templates stay plain: few helpers, and no logic beyond `if` and `range` where needed, so a template still reads like the object it makes.
     - `helm template` prints the plain YAML at any time. It is the bridge between Helm and the Kubernetes objects.
   - **Third-party components from their official charts**, pinned by version: the Gateway API implementation (K5), and Calico if K6 needs it.
   - **No Bitnami charts.** Since August 2025 their versioned images moved to an unmaintained `bitnamilegacy` registry. The stores use the official images already pinned in `infrastructure/compose/compose.yaml`, in our own templates.
   - No operators.
3. **Everything runs in the cluster, in one namespace, `robofleet`.**
   - **Stores** run as single-replica **StatefulSets**, with the same images and versions as compose:
     - PostgreSQL, MongoDB and Kafka each get a PersistentVolumeClaim.
     - **Redis gets no volume.** It is an ephemeral read model, rebuilt from new telemetry (ADR-0007), as it is in compose.
   - **Kafka** runs as one KRaft node:
     - it advertises the pod's stable DNS name (`kafka-0.<headless service>`), and the controller quorum voter matches it;
     - there is no `127.0.0.1` host listener;
     - its `CLUSTER_ID` is fixed in a Secret;
     - it sets `enableServiceLinks: false`, so injected `KAFKA_*` variables are not read as broker config.
   - **Applications** run as **Deployments**: backend, telemetry worker, simulator, frontend and fleet agent.
     - The frontend is static files on an unprivileged nginx image, with a single-page-app fallback.
   - **One-off work** runs as **Jobs**, ordered with Helm hooks:
     1. Kafka topic creation. Auto-create is off, so the topics must exist before any producer starts.
     2. Prisma migrations, then the seed. This needs a separate image target that ships the Prisma CLI.
     3. The fleet agent's PostgreSQL setup, including the INSERT-only work-order role (`FLEET_AGENT_DB_WRITER_PASSWORD`). Without that role the proposal tool of ADR-0020 is silently not offered.
     4. The fleet agent's MongoDB setup (`robofleet-fleet-agent-mongo-db`): the MCP reader user and the FICTIONAL documents.
4. **Images are built locally and loaded into the node** (`kind load docker-image`).
   - No registry yet. This departs from ADR-0015's GHCR images, which were cut on 2026-12-09.
   - Each image is multi-stage and runs as a non-root user.
   - The CI job that builds them (K1) brings back ADR-0015's image build and its critical-vulnerability scan.
   - The fleet agent's image must ship Node.js and the MongoDB MCP server at the path the code computes from the source tree (`tools/incident_notes/mongodb_tools.py`). If it does not, the `mongo_` tools disappear, with only a warning in the log.
5. **Entry point: Gateway API**, not Ingress.
   - The Ingress API is frozen, and the ingress-nginx controller was retired in March 2026 ([Kubernetes blog](https://kubernetes.io/blog/2025/11/11/ingress-nginx-retirement/)). Kubernetes recommends Gateway API.
   - One `Gateway` and three `HTTPRoute`s, with no prefix rewriting:
     - `/` → frontend;
     - `/api` → backend (its global prefix);
     - `/assistant` → fleet agent.
   - Health endpoints are not routed.
   - The implementation was chosen at K5 (owner, 2026-12-16): **NGINX Gateway Fabric 2.9.2** (Apache-2.0), from its official chart `oci://ghcr.io/nginx/charts/nginx-gateway-fabric`, in its own namespace `nginx-gateway`, with the Gateway API **v1.7.0 standard-channel** CRDs pinned to its release. Why it over the other candidates:
     - its chart and images are on ghcr.io; Envoy Gateway's and Traefik's default images are on Docker Hub, whose pull limit already blocks our CI;
     - it needs only the standard channel; Envoy Gateway installs the experimental channel by default;
     - the fixed node port is a value of its chart (`nginx.service.nodePorts`); Envoy Gateway needs a patch through its own `EnvoyProxy` resource, and Traefik's listener port must equal its entrypoint port;
     - it creates the data plane (nginx) in the Gateway's namespace, which keeps the K6 NetworkPolicies in one namespace;
     - measured: 32 MB for the control plane and 35 MB for the data plane under load;
     - [cloud-provider-kind](https://github.com/kubernetes-sigs/cloud-provider-kind) needs an administrator shell on Windows, and Istio or Cilium are too heavy for the laptop.
   - Its Service is a fixed NodePort (30080) that the kind port mapping targets, on `127.0.0.1` only. Its product telemetry is turned off.
   - Our chart holds only the standard `Gateway` and `HTTPRoute` objects, behind `gateway.enabled` (off by default), so it still installs on a cluster without the CRDs.
6. **Configuration and secrets.**
   - Non-secret settings go in **ConfigMaps**.
   - Secrets go in **Secrets**, made by a script. **The script generates fresh values** (JWT secret, database passwords). It does not copy the published development values of `.env.example`.
   - The cluster runs with `NODE_ENV=production`, so the backend's refusal of the published `JWT_SECRET` stays active (ADR-0011 names dev secrets leaking into other environments as a risk).
   - **AWS credentials** for Bedrock:
     - The script exports **short-lived** credentials from the host's SSO or profile chain into a Secret (for example `aws configure export-credentials`, to verify at K6). It never reads keys from `.env`, which holds none (ADR-0017).
     - They expire. The README documents how to refresh the Secret and restart the agent.
     - On a cloud cluster this would be the provider's workload identity (EKS Pod Identity), never keys.
   - Secrets are never committed.
7. **In-cluster modes, off by default, reviewed by the `security-reviewer` before they are done.**
   - **Fleet agent:**
     - one setting makes it bind `0.0.0.0`;
     - it allows plain HTTP to the backend and the MongoDB MCP URL **only for in-cluster service names** (`*.svc.cluster.local`).
   - **Simulator:** the same rule for `SIM_API_BASE_URL`.
   - **NetworkPolicies replace the loopback control**, starting from a default-deny policy:
     - Ingress to the agent only from the Gateway's data plane. It may run in another namespace, so the rule uses a `namespaceSelector`.
     - Egress from the agent:
       - DNS to kube-dns;
       - the backend, PostgreSQL, Kafka and MongoDB;
       - TCP 443 to public IPv4 addresses (private, link-local and shared ranges excluded after the K6 security review).

       Core NetworkPolicy has no domain-name rules, so "only Bedrock" cannot be expressed; 443 also covers the STS and SSO endpoints the credentials need. The policy is stated as what it is.
8. **Replicas.**
   - **Fleet agent:** **1 replica**, with `strategy: Recreate`.
     - Its memory is a ReadWriteOnce volume, and `FLEET_AGENT_MEMORY_DIR` is an absolute path on it. An `fsGroup` lets the non-root user write there.
     - Pending proposals (ADR-0020) live in those session files, so they survive a restart.
   - **Simulator:** 1 replica.
     - It runs with a long `--duration-s`, as `scripts/demo.mjs` does. Otherwise it exits after 60 s and the Deployment restarts it in a loop.
     - An init container waits until the backend is Ready and the seed Job has finished.
   - **Backend:** starts at 1 replica. A second replica needs the login throttle in Redis, which is a new dependency and needs the owner's approval.
9. **Health and resources.**
   - **Backend:** `/health/live` is the liveness probe and `/health/ready` the readiness probe. **Fleet agent:** `/health`.
   - **Telemetry worker:** an `exec` probe checks the **age** of its heartbeat file, not only that it exists.
     - Its threshold is longer than the worker's Redis backoff, because the worker stops beating while it waits out a Redis outage. Otherwise the probe kills it mid-recovery.
     - A startupProbe covers the time before the first beat.
     - The file sits on an `emptyDir` if the root filesystem is read-only.
   - `terminationGracePeriodSeconds` is above each service's longest shutdown flush (ADR-0012).
   - Every container gets CPU and memory requests and limits sized for the laptop.

## Relation to ADR-0017 (fleet agent security)

ADR-0017 accepts two residual risks **because** the agent listens on 127.0.0.1 only:
- a flood of invented tokens that empties the shared pre-auth bucket;
- the bounded discard markers of the token cache (removed on 2026-12-30).

It says a network exposure would need a per-client limit in front. In this ADR the Gateway listens on 127.0.0.1 only, so the risks stay acceptable **on the laptop**. Before any values file that exposes the Gateway beyond the host, a per-client rate limit at the Gateway is required.

ADR-0017 also makes the agent refuse to start when an OpenTelemetry exporter is configured. Tracing the agent (Phase 8) needs a new ADR that supersedes that rule.

## Code changes needed

The chart alone is not enough. These code changes are part of the plan, each in its step's PR:
1. **Fleet agent:** the in-cluster mode (bind address, backend URL, MongoDB MCP URL). This is a security review item.
2. **Simulator:** the in-cluster rule for `SIM_API_BASE_URL`. This is a security review item.
3. **Backend: decide, do not ignore.**
   - The login throttle is keyed by client IP. Behind the Gateway every browser shares the data plane's IP, so the limit becomes 5 logins per minute **for everyone**. Playwright runs and a second user will hit 429.
   - Either the backend trusts the Gateway's forwarded address (an Express `trust proxy` setting limited to the Gateway, which is a security review item), or the limit is accepted as global on the laptop and documented.
   - **Decision (owner, 2026-12-16, at K5): the limit is accepted as global on the laptop. No code change.** Measured on kind:
     - the backend sees every browser as the data plane pod's address;
     - even the data plane cannot see the real client: through Docker Desktop's port mapping, every client arrives as the Docker network's gateway (`172.26.0.1`) with `externalTrafficPolicy: Local`, or as the node's SNAT address (`10.244.0.1`) with `Cluster`. Trusting `X-Forwarded-For` would therefore only forward that one address;
     - this is not new: the host-run backend listens on 127.0.0.1, so every local client already shares one address there.
     - A sixth login inside a minute answers 429 with `Retry-After: 60`, for everyone. The simulator logs in to `backend:3000` from its own pod address, so it has its own count.
   - **For a real deployment (not done, needs approval and a security review):**
     - the backend gets a setting, off by default, that turns on Express's `trust proxy` for the Gateway data plane's addresses only. `@nestjs/throttler` keys on `req.ip`, so the guard does not change;
     - pods have no stable address, so the trusted range would be the pod network. That is only safe once the K6 NetworkPolicies allowing `backend:3000` from the Gateway, the simulator and the fleet agent only are **enforced**. They are in the chart since K6 but this laptop's cluster does not enforce them, so here any pod could still forge `X-Forwarded-For`;
     - the Gateway must see the real client, which needs a real load balancer in front of it, not a laptop port mapping;
     - a per-client limit at the Gateway is required anyway before any exposure beyond the host (see the ADR-0017 relation above).

`BACKEND_HOST` and the telemetry worker need no change.

## K6 notes (2026-12-17)

- **Fleet agent in-cluster mode (code change 1): implemented**, off by default, the simulator's rule: `FLEET_AGENT_IN_CLUSTER=true` (only `true`/`false`), refused without `KUBERNETES_SERVICE_HOST`; binds `0.0.0.0`; plain http to the backend and a MongoDB URL without TLS only for `<service>.<namespace>.svc.cluster.local.` (trailing dot). PostgreSQL and Kafka needed no change (no host rule existed for them). Waiting for the `security-reviewer`.
- **Decision 8: as written.** 1 replica, `Recreate`, a ReadWriteOnce claim at the absolute `FLEET_AGENT_MEMORY_DIR`, `fsGroup` 10001.
- **Decision 6, AWS credentials:** `scripts/k8s-aws-credentials.mjs` runs `aws configure export-credentials --format process` and refuses long-lived keys. The Secret holds the three credential variables only; the region stays a chart value (`FLEET_AGENT_AWS_REGION`, the variable the agent reads). Not run with real credentials: the owner approves that and the first Bedrock call.
- **Gateway timeout:** NGINX Gateway Fabric 2.9.2 rejects the HTTPRoute `timeouts` field. Its nginx keeps the default 60 s read timeout, above the agent's own 30 s deadline, so nothing is configured.
- **Decision 7, NetworkPolicies: written, not enforced on the laptop. This departs from the ADR.** The default-deny test failed: ingress and egress default-deny policies blocked nothing. kindnet's nftables sync fails every second with `operation not supported`, and the Docker Desktop WSL2 kernel (5.15.167.4) is built without `CONFIG_NFT_QUEUE`, which kindnet's policy engine (kube-network-policies, NFQUEUE) needs; this is the likely cause. The Risks section says "we add Calico". Adding a CNI needs the owner's approval, so three options went to the owner: Calico (cluster recreated without kindnet), a kernel with `nft_queue`, or documented non-enforcement.
  - **Owner decision, 2026-12-17: option 3.** The policies are in the chart (`templates/networkpolicies/`, `networkPolicies.enabled`, on by default): a default deny of ingress and egress for every pod of the release, DNS to `kube-system` `kube-dns`, and one policy per app, store and setup Job that allows exactly the flows listed in `infrastructure/helm/README.md` (both sides of each flow). The fleet agent's way out is TCP 443 to any address outside kind's default pod and Service ranges (no domain rule exists in core NetworkPolicy). The Gateway's data plane is a peer, not selected. Chart 0.7.0.
  - **Status:** implemented as API objects, accepted by the API server; **not enforced** here (measured: a denied connection from the telemetry worker to `backend:3000` still connects); **untested for effect**: the only check is a static evaluation of the rendered policies against the flow table. A cluster whose network plugin enforces NetworkPolicy (Calico, Cilium, kindnet on a kernel with `nft_queue`) applies them as written; the README gives the test to run there.
  - **Consequence:** on the laptop any pod can still reach the agent, the backend and the stores. ADR-0017's 127.0.0.1 premise does not hold inside the cluster; the Gateway itself still listens on 127.0.0.1 only. **Acceptance criterion 4 is not met.** A `security-reviewer` pass on the policies is still open.
- **K4 review note:** the store pods set `automountServiceAccountToken: false`.

## Alternatives

- **Docker Desktop's built-in Kubernetes.** One click, but harder to reset and to reproduce in CI. kind creates and deletes clusters from a config file.
- **minikube or k3d.** Both fine. kind is the one the Kubernetes project uses for its own tests and has the best CI story.
- **Plain manifests with Kustomize** (built into `kubectl`). Closer to the raw objects. But the owner wants to learn Helm, the most used packaging tool, and its install, upgrade and rollback cycle. `helm template` keeps the raw objects visible.
- **Bitnami charts for the stores.** Less to write. But see the August 2025 image change above, and they hide the StatefulSets the owner wants to learn.
- **Stores outside the cluster** (keep Compose, or use managed services). This is the usual cloud production design: RDS, MSK, ElastiCache.
  - Locally it teaches less (no StatefulSets or volumes) and mixes two networks.
  - The chart is designed to keep it possible later: a `stores.enabled: false` value in a cloud values file would drop the store StatefulSets and point the apps at managed endpoints.
- **Ingress with ingress-nginx.** Retired in March 2026, so not for new work.

## Consequences

**Pros**
- The owner learns the core objects on a real cluster: Pod, Deployment, StatefulSet, PVC, Service, ConfigMap, Secret, Job, probes, resources, rolling update, Gateway API and NetworkPolicy. On the Helm side: chart, values, hooks, upgrade and rollback.
- It produces the Dockerfiles that the cut scope dropped. CI can build and scan them.
- The chart is designed to move to a cloud cluster with a different values file. That is an intent, not something tested here.

**Cons**
- More moving parts than `pnpm demo`. The host-run dev loop stays the default for coding.
- Memory: the whole stack plus the Kubernetes control plane on 16 GB. Limits must be tight, and Docker Desktop's memory may need raising.
- Host-side tools lose direct access to Kafka and the stores. They use `kubectl port-forward` instead.

**Risks**
- **NetworkPolicy enforcement.** The [kindnet documentation](https://kindnet.sigs.k8s.io/docs/user/network-policies/) says kindnet enforces NetworkPolicy, but older sources say kind's default network does not. K6 starts with a default-deny test. If the policy is not enforced, we add Calico and say so.
- **Kafka in a StatefulSet.** Wrong advertised listeners are the classic failure: clients dial themselves or an unreachable address. K2 checks a produce and a consume from another pod.
- **Expiring AWS credentials.** The assistant answers 503 once the exported credentials expire, until the Secret is refreshed.
- **Honesty.** This is a production-like deployment on a laptop, not production: no backups, no TLS, no high availability, no monitoring stack. The docs label it that way (CLAUDE.md rule 8).

## Acceptance criteria

1. `kind create cluster` from the committed config, then one `helm install robofleet infrastructure/helm/robofleet -f values-kind.yaml`, brings the stack up, and every pod becomes Ready. `helm lint` passes. A `helm upgrade` with a changed value rolls the affected Deployment, and `helm rollback` restores it.
2. On `http://127.0.0.1:<port>`:
   - the dashboard logs in and shows the live robots;
   - the assistant answers (this needs AWS credentials);
   - its tool list includes the `mongo_` tools and the proposal tool.
3. Deleting a pod of each Deployment: it comes back by itself, and the dashboard recovers.
   - The data of PostgreSQL, MongoDB and Kafka survives deleting their pod.
   - Redis's live state comes back from new telemetry.
4. A default-deny test proves the NetworkPolicies are enforced:
   - a test pod cannot reach the fleet agent, and the Gateway can;
   - the agent cannot reach Redis.
5. No Secret value is in git, and the cluster's secrets are not the published development values. Every container runs as non-root, with requests and limits set.
6. The steps, the credential refresh and the measured memory use are written in `infrastructure/helm/README.md`.
