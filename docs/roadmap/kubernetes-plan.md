# Kubernetes plan, and what the remaining phases would add

> **Status: K0 to K6 implemented, with two limits: the NetworkPolicies are not enforced on this laptop, and a real Bedrock chat answer is not verified.** Step **K0 is implemented** (2026-12-16: kind cluster, empty Helm chart, see [infrastructure/helm/README.md](../../infrastructure/helm/README.md)); step **K1 is implemented** (2026-12-16: Dockerfiles for the five apps plus the migrate target, and a CI job that builds and scans them); step **K2 is implemented** (2026-12-16: the four stores as StatefulSets in our chart, the `scripts/k8s-secrets.mjs` Secret script, persistence and cross-pod Kafka checks); step **K3 is implemented** (2026-12-16: four setup Jobs as Helm hooks: Kafka topics, Prisma migrations and seed, the fleet agent's PostgreSQL and MongoDB setup; idempotent, re-run on every upgrade); step **K4 is implemented** (2026-12-16: the backend, telemetry worker and simulator as Deployments with their ConfigMaps, probes, requests and limits; the simulator's in-cluster rule; upgrade, rollback and self-healing checked); step **K5 is implemented** (2026-12-16: the frontend Deployment, NGINX Gateway Fabric 2.9.2 from its official chart, one Gateway and the `/` and `/api` HTTPRoutes; the dashboard and login work on `http://127.0.0.1:8080`; the login limit is global on the laptop, by decision); step **K6 is implemented** (2026-12-17: the fleet agent's in-cluster mode, its Deployment with a memory volume behind the `/assistant` route, the short-lived AWS credential script, `automountServiceAccountToken: false` on the stores, and NetworkPolicies for every pod of the release). **The K6 NetworkPolicies are written but NOT enforced on this laptop, and their effect is untested:** kindnet's policy engine needs `nft_queue`, which the Docker Desktop WSL2 kernel lacks; the owner chose on 2026-12-17 to keep them in the chart for a cluster that enforces them (Calico, Cilium, a kernel with `nft_queue`), see the [README, step K6](../../infrastructure/helm/README.md#step-k6-the-fleet-agent-and-networkpolicies-not-enforced-here). **Not verified:** a real Bedrock chat answer (chat answers 503 until the owner loads short-lived AWS credentials; Bedrock cost). The decision is [ADR-0021](../architecture/adr/0021-local-kubernetes-deployment.md). Each step is its own PR and starts only after the owner approves it; installing `kind` and Helm (and Calico, if needed) also needs the owner's approval.

Part 1 is the plan to run the platform on a local Kubernetes cluster. Part 2 lists the phases that stay Proposed: what each one would bring, and how it would fit into the cluster later.

## Part 1: the Kubernetes plan

### Goal

Run the whole platform on a one-node kind cluster on the laptop, the way it would run in production, so the owner learns how Kubernetes works. This is **production-like, not production**: no backups, no TLS, no high availability, no monitoring stack yet.

### Target picture

```mermaid
flowchart LR
  host["Browser on the host<br/>127.0.0.1"] --> gw["Gateway<br/>(Gateway API)"]
  subgraph cluster["kind cluster, namespace robofleet"]
    gw -->|"/"| fe["frontend<br/>Deployment"]
    gw -->|"/api"| be["backend<br/>Deployment"]
    gw -->|"/assistant"| ag["fleet agent<br/>Deployment, 1 replica, PVC"]
    sim["simulator<br/>Deployment"] --> kafka[("Kafka<br/>StatefulSet")]
    kafka --> tw["telemetry worker<br/>Deployment"]
    tw --> redis[("Redis<br/>StatefulSet")]
    be --> pg[("PostgreSQL<br/>StatefulSet")]
    be --> redis
    ag --> be
    ag --> pg
    ag --> kafka
    ag --> mongo[("MongoDB<br/>StatefulSet")]
    jobs["Jobs: topics, migrations + seed,<br/>agent DB setup"] -.-> pg
    jobs -.-> kafka
  end
  ag --> bedrock["Amazon Bedrock<br/>(outside)"]
```

### Steps

Each step ends with something that runs and a short README section on what it teaches.

| Step | What we build | Kubernetes concepts learned | Done when |
|---|---|---|---|
| **K0** | Install kind and Helm (approval). A committed cluster config in `infrastructure/kind/` (one node, a port mapping with `listenAddress: 127.0.0.1`). An empty chart `infrastructure/helm/robofleet/`. `infrastructure/helm/README.md` | cluster, node, `kubectl`, context; chart, release, values | `kind create cluster` works; `kubectl get nodes` is Ready; `helm lint` passes |
| **K1** | Dockerfiles: backend (plus a migrate target with the Prisma CLI), telemetry worker, simulator, fleet agent (with Node.js and the MongoDB MCP server), frontend. Multi-stage, non-root, pinned base images. A CI job builds and scans them (ADR-0015) | image, layers, non-root user | each image builds and starts on its own; the scan has no critical finding |
| **K2** | Stores as StatefulSets with a headless Service, as templates in our chart. PostgreSQL, MongoDB and Kafka get a PVC; Redis gets none (an ephemeral read model, ADR-0007). Kafka: one KRaft node advertising its pod DNS name, `enableServiceLinks: false`, a fixed `CLUSTER_ID`. A script generates fresh secrets | StatefulSet, PVC, headless Service, Secret; templates, `helm template`, `helm install` | the four stores are Ready; PostgreSQL, MongoDB and Kafka data survive deleting their pod; a test pod produces and consumes a Kafka message |
| **K3** | Jobs ordered with Helm hooks: Kafka topics, Prisma migrations then the seed, the fleet agent's PostgreSQL setup (with the INSERT-only writer role), the fleet agent's MongoDB setup | Job, restart policy, ordering; Helm hooks (`post-install`, `pre-upgrade`) | the Jobs complete; the tables, roles, topics and Mongo documents exist |
| **K4** | Deployments + Services for the backend, telemetry worker and simulator. The simulator's in-cluster rule (code change), a long `--duration-s`, 1 replica, an init container that waits for the backend and the seed. ConfigMaps, probes (the worker's heartbeat age), requests and limits | Deployment, ReplicaSet, probes, resources, rolling update; `helm upgrade`, `helm rollback` | live robots appear in Redis; the backend is Ready; killing a pod self-heals; `helm rollback` works |
| **K5** | Frontend Deployment (nginx with a single-page-app fallback) and the entry point: one Gateway, three HTTPRoutes with no prefix rewriting. The Gateway API implementation from its official chart, chosen after a Windows test (done: NGINX Gateway Fabric 2.9.2; the `/assistant` route waits for K6). Decide the login throttle behind the Gateway (done: global on the laptop, see below) | Gateway API, HTTPRoute; installing a third-party chart | the dashboard works on `http://127.0.0.1:<port>`, login included |
| **K6** | The fleet agent: its in-cluster mode (code change), a PVC for its memory (absolute `FLEET_AGENT_MEMORY_DIR`, `fsGroup`), `Recreate`, 1 replica, short-lived AWS credentials as a Secret. NetworkPolicies from default-deny (DNS, the stores, the backend, 443 outside), after a test that kindnet enforces them. They also close the K4 security review's open item: the backend listens on `0.0.0.0:3000` with no policy, so any pod can reach it; allow `backend:3000` only from the simulator, the fleet agent and the Gateway. Security review | NetworkPolicy, volumes for app state, why some apps cannot scale | the assistant answers with its `mongo_` and proposal tools; a test pod cannot reach the agent and the agent cannot reach Redis; a test pod cannot reach the backend, the simulator can; the `security-reviewer` finds nothing open. **Status (2026-12-17): done, with two limits.** Done: the in-cluster mode, the Deployment, volume and route, the credential script, the tools listed at start (`mongo_` and proposal), chat 503 through the Gateway without credentials, and the NetworkPolicies in the chart (15 objects: default deny, DNS, one per app, store and setup Job; accepted by the API server; a static check of the rendered policies against the flow table passed). **Not enforced on this laptop** (kindnet without `nft_queue`; owner decision "option 3", 2026-12-17), so the checks "a test pod cannot reach the agent / the backend" and "the agent cannot reach Redis" are **not met here**: measured, a denied connection still connects. Open: a real Bedrock answer (owner's approval), enforcement on a cluster that supports it, a `security-reviewer` pass on the NetworkPolicies |

**Optional follow-ups** (each needs its own approval):
- Move the backend's login throttle to Redis, then run 2 backend replicas and watch a rolling update with no downtime.
- Run 2 telemetry workers and watch Kafka rebalance the partitions between them.
- A CI job that runs `helm lint`, creates a kind cluster, installs the chart and runs the smoke test.

### Changes to existing code

Three, all small, the first two reviewed by the `security-reviewer`:
1. **Fleet agent (K6):** an in-cluster mode, off by default. It binds `0.0.0.0` and allows plain HTTP to the backend and the MongoDB MCP URL only for in-cluster service names. Today it refuses non-loopback plain-HTTP addresses on purpose (ADR-0017, ADR-0019); NetworkPolicies take over that role in the cluster (in the chart since K6, but not enforced on the laptop's kind cluster).
2. **Simulator (K4):** the same in-cluster rule for `SIM_API_BASE_URL`, which it refuses today unless it is loopback.
3. **Backend (K5), a decision:** the login throttle is per client IP, and behind the Gateway every browser shares one IP, so the limit (5 per minute) becomes global. Either trust the Gateway's forwarded address (`trust proxy`, limited to the Gateway, reviewed) or accept and document a global limit on the laptop. **Decided at K5: a global limit on the laptop, no code change** (measured: behind the kind port mapping every client has the same address anyway; the `trust proxy` option is kept in ADR-0021 for a real deployment).

`BACKEND_HOST` is already a setting (the container sets `0.0.0.0`) and the telemetry worker needs nothing. The host-run dev loop (`pnpm demo`) stays the default for coding.

### Resources

The laptop has 16 GB of RAM. Every container gets requests and limits. The measured total goes in the README at the end of K6. If the stack does not fit, the simulator runs fewer robots and Kafka gets a smaller heap.

## Part 2: the phases that stay Proposed

For each phase: what it would add to the project, and how it would plug into what exists, including the cluster.

### Phase 2: event hardening

- **What it adds:** the telemetry path survives bad messages and restarts.
  - Telemetry history in MongoDB (charts over time), in its own database with its own writer user (single writer, ADR-0007); today's MongoDB data belongs to the fleet agent.
  - Dedupe of replayed events.
  - A dead-letter topic (DLQ) with retries for poison messages.
  - Backpressure when Redis is slow.
  - A liveness monitor that marks a robot **STALE** or **OFFLINE** when its telemetry stops.
- **Why it matters:** today a robot that stops sending simply freezes on the map. Phase 2 turns that into a visible state, and an alert later.
- **How to integrate:** all of it lives in the telemetry worker and in new Kafka topics that are already designed (`robot.lifecycle.v1`, the DLQ). The backend gets a consumer for lifecycle events.
  - **In Kubernetes:** a new topic in the topics Job. The monitor runs inside the telemetry worker (no new Deployment); the worker Deployment uses `strategy: Recreate` (step H5, implemented 2026-12-23, ADR-0022).
  - **Smallest useful slice (owner decision, 2026-12-17):** history, dedupe and DLQ first, then the STALE/OFFLINE monitor (steps H1 to H5 of the [Phase 2 plan](phase-2-plan.md)).

### Phase 3, the rest: real-time WebSocket

- **What it adds:** the dashboard gets pushed updates instead of polling `/robots/live`. Conflation sends at most one update per robot per tick.
- **How to integrate:** a WebSocket gateway module in the backend, reading Redis.
  - **In Kubernetes:** the HTTPRoute must allow WebSocket upgrades. With more than one backend replica, each replica runs its own broadcast consumer (ADR-0010).

### Phase 4: missions and control

- **What it adds:** the robots stop being only observed and start being commanded.
  - Missions with state machines.
  - A direct command channel (never through Kafka, ADR-0008).
  - Control leases (one operator at a time).
  - The **simulated safety controller** in the simulator: watchdog, limits, E-stop.
  - A teleoperation console, and incidents.
- **Why it matters:** it is the core of a fleet *management* product. It is also where the "an LLM never controls a robot" rule becomes concrete: an agent proposal would become a mission only through this path, with human approval.
- **How to integrate:** new backend modules (missions, control) with a transactional outbox. The command channel's technology is decided at Phase 4 start (ADR-0008); for example a command endpoint in the simulator.
  - **In Kubernetes:** the safety controller stays inside the simulator pod and works without the network. If the channel is a direct connection, it becomes a Service between the backend and the simulator.

### Phase 5: service extraction

- **What it adds:** a module leaves the monolith only when a criterion is demonstrated (independent scaling, failure isolation and so on; see the [roadmap](implementation-roadmap.md#extraction-criteria)). The first candidate is Control. It comes with an API gateway, OIDC login, service-to-service credentials and contract tests.
- **How to integrate:** an extracted service is one more Deployment, with its own database credentials and its own HTTPRoute.
  - **Kubernetes is what makes this phase cheap:** deploying a new service is a new template folder in the chart. It only makes sense after Phase 4, when Control exists.

### Phase 6: ROS 2 and Gazebo

- **What it adds:** a real robotics stack.
  - A Robotics Gateway (rclpy) that bridges ROS 2 topics to the platform.
  - A Gazebo warehouse with a TurtleBot.
  - `/cmd_vel` through the control channel, and a virtual camera.
- **Why it matters:** it proves the platform speaks ROS 2. The Python simulator already follows ROS conventions (REP-103 frames, SI units) so the switch is an adapter (ADR-0009).
- **How to integrate:** the gateway publishes the same telemetry contract to Kafka, so nothing downstream changes.
  - **In Kubernetes:** Gazebo needs a GPU-friendly host and runs in WSL2, outside the cluster. The gateway can run as a pod, or next to Gazebo.

### Phase 7, the rest: more agents and RAG

- **What it adds:** a retrieval layer (RAG) over the fleet documentation, and possibly specialist agents behind the current one (Strands agents-as-tools).
  - Already built: MCP, memory, proposals with human approval (ADR-0019, ADR-0020), and an eval runner (first full results: 2026-12-27, `services/fleet-agent/README.md`; the live approval by a seeded maintenance engineer is still open in ADR-0020).
- **How to integrate:** a new read-only tool in the fleet agent, backed by a vector store.
  - **In Kubernetes:** one more StatefulSet if the vector store is self-hosted, and one more allowed destination in the agent's NetworkPolicy.

### Phase 8: production engineering

- **What it adds:** the ability to say how the system behaves under load, with numbers.
  - **Observability:** OpenTelemetry traces, then Prometheus and Grafana for lag, latency and error rates.
  - **Load tests** with k6, and **failure injection**.
  - **Security hardening:** Kafka ACLs, mTLS.
  - **Delivery:** continuous delivery, and Terraform for a cloud cluster (needs a cost approval).
- **How to integrate:** the Kubernetes plan above is the first part of this phase.
  - **Next:** a Prometheus + Grafana stack in the cluster, then traces. Tracing the fleet agent needs a new ADR: today it refuses to start when an OpenTelemetry exporter is set (ADR-0017).
  - **AWS:** proposed on 2026-12-27 in the [AWS demo plan](aws-demo-plan.md) ([ADR-0025](../architecture/adr/0025-aws-single-server-demo.md)): a cloud values file for the same chart on one server, stores included, with the server's IAM role instead of the AWS keys Secret. Managed stores stay possible later (`stores.enabled: false`).

### Suggested order after Kubernetes

1. **Phase 2, steps H1 to H5** ([Phase 2 plan](phase-2-plan.md), owner decision 2026-12-17): MongoDB history, dedupe, DLQ, then the STALE/OFFLINE monitor.
2. **Phase 8, metrics:** Prometheus and Grafana in the cluster, to see lag and latency for real.
3. **Phase 4:** the big one. Plan it as its own project.
