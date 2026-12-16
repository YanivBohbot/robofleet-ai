# RoboFleet on Kubernetes (kind + Helm)

> **Status: step K0 implemented** (2026-12-16): the local cluster and an empty chart. The platform itself is not deployed yet; steps K1 to K6 add it ([plan](../../docs/roadmap/kubernetes-plan.md), [ADR-0021](../../docs/architecture/adr/0021-local-kubernetes-deployment.md)). This is a **production-like** setup on a laptop, not production: no backups, no TLS, no high availability.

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

## How the files fit

| File | Role |
|---|---|
| `infrastructure/kind/cluster.yaml` | The cluster: one node, its image pinned by digest, node port 30080 published on **127.0.0.1**:8080 only (for the Gateway, step K5) |
| `robofleet/Chart.yaml` | The chart's name and versions (`version` = the chart, `appVersion` = the platform) |
| `robofleet/values.yaml` | Default values; later steps add one section per component |
| `robofleet/values-kind.yaml` | Only what differs on the laptop |
| `robofleet/templates/_helpers.tpl` | The labels every object carries |
| `robofleet/templates/platform-info.yaml` | K0's only object: a ConfigMap saying what was installed |
| `robofleet/templates/NOTES.txt` | What Helm prints after an install |

## Changing the platform after it is deployed

Nothing is frozen. The loop for a new feature or a fix:

1. Change the code, test it as today (`pnpm verify`, PR, CI green, merge).
2. Build the new image with a new tag (step K1 adds the Dockerfiles; CI builds them).
3. Put the new tag in the values (or `--set backend.imageTag=...`) and run `helm upgrade`. Kubernetes replaces the pods one by one; the readiness probe keeps traffic on the old pod until the new one is ready.
4. Something is wrong: `helm rollback robofleet <previous revision>`.

A new component (for example the Phase 2 offline monitor) is a new folder under `templates/` and a new section in `values.yaml`, released the same way.
