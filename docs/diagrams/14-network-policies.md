# 14. NetworkPolicies: the only allowed flows

The chart starts from a default deny (no ingress, no egress) for every pod of the release, allows DNS to `kube-dns`, then opens exactly the flows drawn here. Anything not drawn is refused. **These policies are in the chart but not enforced on the laptop**: kind's network plugin (kindnet) needs `nft_queue`, which the Docker Desktop WSL2 kernel lacks (measured). Their effect is untested; a plugin that enforces NetworkPolicy (Calico, Cilium) would apply them as written.

![NetworkPolicies allowed flows](./14-network-policies.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [14-network-policies.html](./14-network-policies.html)

```mermaid
flowchart LR
  GW["Gateway data plane"] -->|"/ :8080"| FE["Dashboard"]
  GW -->|"/api :3000"| BE["Backend"]
  GW -->|"/assistant :8100"| AG["Fleet agent"]
  SIM["Simulator"] -->|":3000"| BE
  SIM -->|":19092"| K[("Kafka")]
  W["Telemetry worker"] -->|":19092"| K
  W -->|":6379"| R[("Redis")]
  BE -->|":5432"| PG[("PostgreSQL")]
  BE -->|":6379"| R
  AG -->|":3000"| BE
  AG -->|":5432"| PG
  AG -->|":27017"| M[("MongoDB")]
  AG -->|":19092"| K
  AG -.->|"TCP 443, public IPv4 only"| BR["Amazon Bedrock"]
  J["Setup Jobs"] -.->|":19092"| K
  J -.->|":5432"| PG
  J -.->|":27017"| M
```

Not drawn: every release pod may reach `kube-dns` on 53 (UDP and TCP); Kafka may reach itself on 19092 and 29093 (its KRaft controller). The agent's 443 rule excludes the private, link-local and shared ranges, so it cannot reach the LAN or the host.

## Status

| Element | Status |
|---|---|
| 15 NetworkPolicies in the chart, rendered and accepted by the API server | Implemented (K6, owner decision "option 3") |
| Enforcement on the laptop's kind cluster | Not enforced (measured): a forbidden connection still succeeds |
| Effect on an enforcing plugin | Untested; procedure in the Helm README |
| Kafka authentication (SASL, ACLs) | Not done: any pod allowed on 19092 can produce and consume every topic |

## Source of truth

- [infrastructure/helm/robofleet/templates/networkpolicies/](../../infrastructure/helm/robofleet/templates/networkpolicies/)
- [infrastructure/helm/robofleet/values.yaml](../../infrastructure/helm/robofleet/values.yaml) (`networkPolicies`)
- [infrastructure/helm/README.md](../../infrastructure/helm/README.md), section "NetworkPolicies: in the chart, not enforced on this cluster"
