# AWS demo plan: one server, paused between demos

> **Status: step A1 done (2026-12-27, [results](#step-a1-results-2026-12-27)); A2 to A6 paused by the owner the same day because of the running cost. No AWS resource exists.** The decision, the prices and the alternatives are in [ADR-0025](../architecture/adr/0025-aws-single-server-demo.md). Each step is its own PR and starts only after the owner approves it. A step that costs money says so.

## Goal

Run the platform on AWS for a few dollars per month, stop it after a demo and resume it on another day, with a pipeline that deploys and rolls back.

```mermaid
flowchart LR
  PR[Pull request] --> CI[CI: tests, build, scan]
  CI -->|merge to main| REG[(GHCR<br/>images + chart, by SHA)]
  REG -.->|pull| K3S
  WF[Manual workflow<br/>deploy or roll back] -->|OIDC, then SSM| K3S
  ME[Owner's laptop] -->|SSM tunnel<br/>127.0.0.1:8080| K3S
  subgraph AWS["AWS us-east-1"]
    subgraph EC2["One EC2 server, no inbound port"]
      K3S["k3s: apps + stores<br/>(same Helm chart)"]
    end
    BR[Amazon Bedrock]
  end
  K3S -->|server's IAM role| BR
```

## Daily use (to build)

| Command | What it does | What is billed afterwards |
|---|---|---|
| `node scripts/aws-demo.mjs up` | Starts the server, waits until the platform is ready, opens the tunnel | Server, IP and disk |
| `node scripts/aws-demo.mjs down` | Stops the server and keeps the data | Disk only, about $1.60 per month |
| `node scripts/aws-demo.mjs status` | Shows whether it runs, and since when | |
| `terraform destroy` | Deletes everything, data included | About $0 |

If the owner forgets `down`, the server stops by itself.

## Steps

| Step | What we build | Done when | Cost |
|---|---|---|---|
| **A1** Ready on the laptop | Run the current version in the local kind cluster (the last run there was before the Phase 2 worker changes), with a real Bedrock answer. Measure the memory again | The dashboard and the assistant work in kind, and the memory is written down | A few Bedrock questions |
| **A2** The server | Terraform: network, server, IAM role, state bucket, automatic stop, budget alert. k3s with a pinned version, without its Traefik and ServiceLB, with graceful node shutdown | `up`, `down` and `destroy` work on an empty cluster. The server stops by itself. A port scan finds nothing open | First AWS cost |
| **A3** The platform on it | CI publishes the images and the chart to GHCR. `values-aws.yaml`. NGINX Gateway Fabric. The Secrets. The fleet agent's IMDS rule | All pods are Ready, the assistant answers, the NetworkPolicy test blocks a denied connection, and the `security-reviewer` finds nothing open | A few hours of server |
| **A4** Deploy and roll back | The manual GitHub workflow (OIDC and one SSM document), with a smoke test after each deployment | A chosen SHA is deployed, then the previous one. A deliberately broken version rolls back by itself | A few hours of server |
| **A5** Resume on another day | Stop, wait at least one day, then `up`. Destroy, then create again | The data and the robots are back. Both times and the real cost are written down | A few hours of server |
| **A6** Later, optional | A public link (HTTPS and a per-client rate limit first), Prometheus and Grafana, backups | One decision for each | To estimate |

A3 is the largest step. It can be split into two PRs: publishing first, then the installation.

## Step A1 results (2026-12-27)

The code of `main` at `3a7311c` ran in the local kind cluster (chart 0.10.0, images built that day).

- **Platform:** the dashboard and the login work, the 5 robots are ONLINE and move, and the worker writes the telemetry history to MongoDB. This is the first run of the Phase 2 worker in the cluster.
- **Memory:** 2.9 GiB for the whole node at first, 3.3 GiB three hours later, after the questions. 8 GiB is enough for the server.
- **Assistant:** three real Nova Lite answers in 2.4 to 3.7 seconds each, with one-hour credentials limited to that model. Two were right. **One was wrong:** asked about major incidents of robot 3, it gave the one of robot 2. It had read all the notes without a filter (cause and fix: [ADR-0019](../architecture/adr/0019-mcp-tool-sources-and-session-memory.md), revision of 2026-12-27).
- **The upgrade failed once** on a setting left by the old release. The fix is in the [Helm README](../../infrastructure/helm/README.md#changing-the-platform-after-it-is-deployed). A new cluster is not affected.
- **The laptop ran out of memory** after the image builds, and Kubernetes components restarted because the API server answered too slowly. On AWS, CI builds the images, not the server.

## What the owner must do before A2

- Accept ADR-0025.
- Check the AWS account: MFA on the root user, and any free credits left.
- Approve the installation of two tools on the laptop: Terraform and the Session Manager plugin.
- Give an email address for the budget alert. It stays out of git.

## Points to watch

Known differences between kind and k3s, each of which would break the demo:

- **NetworkPolicies are enforced for the first time.** Run the test of the [Helm README](../../infrastructure/helm/README.md) ("How to test them on a cluster that enforces NetworkPolicy"), and check the setup Jobs too.
- **The assistant needs the metadata service**, which today's policies block. Without the new rule, chat answers 503.
- **The storage class** is `local-path`, not `standard`.
- **Image pull:** the kind values say `Never`. A new GHCR package may be private at first, and then the pull fails.
- **The Secrets come before Helm.** `scripts/k8s-secrets.mjs` runs from the laptop through a second tunnel, to the Kubernetes API. It refuses a cluster that is not kind unless `--allow-any-context` is given.
- **After a pause,** Kafka deletes telemetry older than 24 hours, and Redis starts empty and fills again from new telemetry. Both are expected.
- **Migrations** must work with the previous version of the code, or a rollback breaks the backend. Add a column first; remove the old one in a later release.

## Not in this plan

- Missions and robot control (Phase 4): the next product step. They will be deployed through the same pipeline.
- ROS 2 and Gazebo (Phase 6): Gazebo stays on the owner's PC.
- High availability, managed stores (RDS, MSK) and EKS: too expensive for a demo.
