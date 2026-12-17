# 12. Helm install: from an empty cluster to a running release

What happens when the chart is installed on the kind cluster. The Secrets come first, from two scripts (Helm never writes a Secret). `helm upgrade --install` renders the templates with `values-kind.yaml` and sends every release object at once. The pods start while the four setup Jobs run as Helm hooks, one at a time, lowest weight first. A failed Job stops the command and marks the release failed.

![Helm install workflow](./12-helm-install.svg)

Interactive viewer (download the HTML and open it in a browser; GitHub shows it as source): [12-helm-install.html](./12-helm-install.html)

```mermaid
flowchart LR
  C["kind create cluster + kind load docker-image"] --> S["k8s-secrets.mjs: Secret robofleet-stores"]
  C -.->|optional| A["k8s-aws-credentials.mjs: Secret robofleet-aws"]
  S --> H["helm upgrade --install, values-kind.yaml"]
  H --> O["Send release objects: StatefulSets, Deployments, Gateway, NetworkPolicies"]
  O -->|at the same time| P["Pods start, init containers wait"]
  O -->|post-install hooks| J0["kafka-topics, weight 0"]
  J0 --> J10["backend-migrate, weight 10"]
  J10 --> J20["fleet-agent-db 20, fleet-agent-mongo-db 30"]
  J20 -->|all Complete| R["Release deployed, 127.0.0.1:8080 serves"]
  P -->|rollouts Ready| R
  J10 -.->|any Job fails| F["Release failed, helm rollback"]
```

## On `helm upgrade`

The Jobs are `pre-upgrade` hooks: they run **before** the new objects are applied, so the migrations land before the new backend rolls out. Every Job is idempotent, so re-running them on each upgrade is safe. `helm rollback` does not undo a migration. Hook Jobs stay after `helm uninstall`, so their logs can be read.

## Status

| Element | Status |
|---|---|
| Secret scripts, chart, hook Jobs and their order | Implemented (K2 to K6) |
| Short-lived AWS credentials Secret | Implemented as a script; not loaded in the cluster yet (owner's approval) |

## Source of truth

- [infrastructure/helm/robofleet/templates/_helpers.tpl](../../infrastructure/helm/robofleet/templates/_helpers.tpl) (`robofleet.jobHookAnnotations`), [templates/jobs/](../../infrastructure/helm/robofleet/templates/jobs/)
- [scripts/k8s-secrets.mjs](../../scripts/k8s-secrets.mjs), [scripts/k8s-aws-credentials.mjs](../../scripts/k8s-aws-credentials.mjs)
- [infrastructure/helm/README.md](../../infrastructure/helm/README.md), steps K3 and K4
