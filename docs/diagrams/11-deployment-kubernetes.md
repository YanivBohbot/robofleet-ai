# 11. Kubernetes deployment: the kind cluster on one laptop

The same platform as [05-deployment-local](./05-deployment-local.md), but every app and store runs as a pod in a local [kind](https://kind.sigs.k8s.io/) cluster, installed by our Helm chart `infrastructure/helm/robofleet` (0.7.0). The only door from the host is `127.0.0.1:8080`, mapped to the Gateway's NodePort 30080. NGINX Gateway Fabric (its own Helm release, namespace `nginx-gateway`) programs an NGINX data plane that routes `/` to the dashboard, `/api` to the backend and `/assistant` to the fleet agent. The four stores are StatefulSets; the setup work (Kafka topics, Prisma migrations and seed, the fleet agent's PostgreSQL and MongoDB setup) runs as Helm hook Jobs on every install and upgrade. Secrets are written by two scripts, never by Helm. The only connection that leaves the machine is the fleet agent's HTTPS call to Amazon Bedrock. This is **production-like, not production**: one node, no backups, no TLS, no high availability.

![Kubernetes deployment: the kind cluster, its namespaces, workloads and flows](./11-deployment-kubernetes.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [11-deployment-kubernetes.html](./11-deployment-kubernetes.html)

```mermaid
flowchart TB
  B["Browser"] -->|"127.0.0.1:8080 to NodePort 30080"| GW
  subgraph KIND["kind cluster robofleet (one node), Helm chart robofleet 0.7.0"]
    subgraph NGFNS["namespace nginx-gateway"]
      NGF["NGF control plane, NGINX Gateway Fabric 2.9.2"]
    end
    subgraph RF["namespace robofleet: default-deny NetworkPolicies (not enforced on kind here)"]
      GW["Gateway robofleet, NGINX data plane, 3 HTTPRoutes"]
      FE["Dashboard, Deployment :8080"]
      BE["NestJS backend, Deployment :3000"]
      AG["Fleet agent, 1 replica, Recreate, memory PVC :8100"]
      SIM["Simulator, Deployment"]
      W["Telemetry worker, Deployment"]
      K[("Kafka 4.4 KRaft, StatefulSet + PVC")]
      PG[("PostgreSQL 18.7, StatefulSet + PVC")]
      R[("Redis 8.12, StatefulSet")]
      M[("MongoDB, StatefulSet + PVC")]
      J["Setup Jobs, Helm hooks"]
      S["Secrets robofleet-stores, robofleet-aws"]
    end
  end
  NGF -.->|programs NGINX| GW
  GW -->|"/"| FE
  GW -->|"/api"| BE
  GW -->|"/assistant"| AG
  SIM -->|login, register| BE
  SIM -->|produce telemetry| K
  W -->|consume| K
  W -->|write live:v1| R
  BE -->|Prisma| PG
  BE -->|read live:v1| R
  AG -->|GET, user token| BE
  AG -->|read-only role| PG
  AG -->|MongoDB MCP| M
  AG -->|read telemetry| K
  J -.->|create topics| K
  J -.->|migrate, seed| PG
  J -.->|collections, reader| M
  S -.->|secretKeyRef| BE
  S -.->|optional AWS keys| AG
  AG -.->|HTTPS 443| BR["Amazon Bedrock, us-east-1"]
```

## How it is installed

1. `kind create cluster --config infrastructure/kind/cluster.yaml` (once), then `kind load docker-image` for the five app images.
2. `node scripts/k8s-secrets.mjs` writes the `robofleet-stores` Secret (random values, never printed). Optional: `node scripts/k8s-aws-credentials.mjs --profile <p>` writes short-lived AWS keys to `robofleet-aws`.
3. The Gateway API CRDs and NGINX Gateway Fabric from its official chart (release `ngf`).
4. `helm upgrade --install robofleet infrastructure/helm/robofleet -f infrastructure/helm/robofleet/values-kind.yaml -n robofleet --timeout 12m`: the stores start, the hook Jobs run in weight order (kafka-topics 0, backend-migrate 10, fleet-agent-db 20, fleet-agent-mongo-db 30), then the Deployments roll out.

Every pod runs as non-root with a read-only root filesystem, all capabilities dropped, seccomp `RuntimeDefault`, no service account token and no service links. Each app reads its settings from its own ConfigMap; a change there restarts only that app (`checksum/config` annotation).

## Status

| Element | Status |
|---|---|
| kind cluster, chart, stores, hook Jobs, the five apps, Gateway and routes (steps K0 to K6) | Implemented (2026-12-17, release revision 21) |
| NetworkPolicies (default deny, then one allow-list per pod) | In the chart, **not enforced** on this laptop (kindnet needs `nft_queue`, missing from the WSL2 kernel); effect untested |
| Real Bedrock answer from the in-cluster agent | Not verified: needs the owner's short-lived AWS credentials. Without them chat answers 503 |
| Backups, TLS, high availability, a cloud cluster | Proposed, not in scope |
| Safety | No safety controller runs here. The Proposed one is simulated only, never certified |

## Source of truth

- [infrastructure/kind/cluster.yaml](../../infrastructure/kind/cluster.yaml), [infrastructure/helm/nginx-gateway-fabric/values-kind.yaml](../../infrastructure/helm/nginx-gateway-fabric/values-kind.yaml)
- [infrastructure/helm/robofleet/](../../infrastructure/helm/robofleet/) (`values.yaml`, `values-kind.yaml`, `templates/`)
- [scripts/k8s-secrets.mjs](../../scripts/k8s-secrets.mjs), [scripts/k8s-aws-credentials.mjs](../../scripts/k8s-aws-credentials.mjs)
- [infrastructure/helm/README.md](../../infrastructure/helm/README.md), [docs/roadmap/kubernetes-plan.md](../roadmap/kubernetes-plan.md), [ADR-0021](../architecture/adr/0021-local-kubernetes-deployment.md)
