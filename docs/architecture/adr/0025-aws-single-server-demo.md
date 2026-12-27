# ADR-0025: Run the AWS demo on one EC2 server with k3s, paused between demos

- **Status:** Paused by the owner (2026-12-27): the running cost is too high for a demo. The owner preferred this option to ECS and EKS, then stopped before step A2. Nothing is built and no AWS resource exists.
- **Date:** 2026-12-27
- **Deciders:** project owner, with Claude Code as engineering partner
- **Implementation:** Phase 8 (subset), steps A1 to A6 of the [AWS demo plan](../../roadmap/aws-demo-plan.md)
- **Related:** [ADR-0015](0015-ci-cd-and-delivery-workflow.md) (CI/CD, images on GHCR), [ADR-0017](0017-strands-agents-on-bedrock.md) (fleet agent security), [ADR-0021](0021-local-kubernetes-deployment.md) (Kubernetes and the Helm chart)

## Context and problem

The owner wants the platform on AWS, with a CI/CD pipeline that can deploy and roll back. Two conditions, given on 2026-12-27:

1. It costs as little as possible.
2. The demo can be stopped, then resumed on another day.

What we already have: container images built and scanned by CI, and a Helm chart that runs the whole platform on one Kubernetes node (kind). The node used 3.23 to 3.37 GiB of memory at step K6 (2026-12-17).

`system-design.md` proposed ECS Fargate with managed stores. That design is always on, so it does not meet condition 1.

## Decision

1. **One EC2 server running [k3s](https://docs.k3s.io/)**, a small Kubernetes distribution. Same Helm chart, one more values file (`values-aws.yaml`). The stores stay in the cluster.
   - `t3a.large` (2 vCPUs, 8 GiB) in `us-east-1`, the Region of the Bedrock model. 4 GiB is too small for the measured memory.
   - 20 GB gp3 disk. An EBS volume can grow later but not shrink.
   - CPU credits in `unlimited` mode. T3a servers get no launch credits, so in `standard` mode a fresh server would start slowly.
2. **Two ways to stop.**
   - **Pause:** stop the server. Only the disk is billed, and the data stays.
   - **Destroy:** `terraform destroy` for a long break. Almost nothing is billed. The data is fictional and is created again by the seed.
3. **Stopping does not depend on memory.** A timer on the server shuts it down after a few hours, and the server's shutdown behavior is `stop`. A nightly scheduled stop is the second safety. A budget alert is the third: it arrives late, so it is a warning and not a limit.
4. **No public entrance.** The security group has no inbound rule. The owner opens the dashboard through an SSM Session Manager tunnel, on `http://127.0.0.1:8080`, as on the laptop.
   - No domain, TLS certificate, load balancer or fixed IP to pay for.
   - It keeps the condition of ADR-0017 and ADR-0021: a per-client rate limit is required before the Gateway is reachable from outside the host.
   - The server still needs a way out (SSM, GHCR, Bedrock). It uses an automatic public IPv4 address, billed only while the server runs, instead of a NAT gateway.
   - A public link for visitors is a separate, later decision (step A6).
5. **Everything on AWS is created with Terraform**, in `infrastructure/terraform/`. The state goes in a private S3 bucket, never in git.
6. **Delivery.**
   - A merge to `main` publishes the images and the chart to GHCR, tagged with the commit SHA.
   - The server is usually off, so a merge does not deploy by itself. A manual GitHub workflow deploys or rolls back a chosen SHA while the server runs, and the resume command can deploy the latest one.
   - A failed upgrade goes back to the previous release (`helm upgrade --rollback-on-failure`).
   - GitHub signs in to AWS with OIDC: no stored AWS key. The repository is public, so the role trusts only this repository's protected `aws-demo` environment, limited to `main`. It may only run one deployment document on this one server.
7. **Bedrock access comes from the server's IAM role**, through the instance metadata service (IMDS), not from a copied key.
   - IMDSv2 is required, with a hop limit of 2, so that a pod can reach it.
   - The chart gets one more NetworkPolicy rule, off by default: only the fleet agent may reach `169.254.169.254` on port 80. Today's policies block it, and k3s enforces them.
   - The role is written by hand: Bedrock on the allowed Nova models, the SSM calls that the tunnel needs, and nothing else. It does not use `AmazonSSMManagedInstanceCore`, which also reads Parameter Store.

## Cost

Prices read on 2026-12-27, `us-east-1`, before taxes. A month is 730 hours.

| Item | Unit price | Paused all month | 20 h per month | Always on |
|---|---|---|---|---|
| Server `t3a.large` | $0.0752 per hour | $0 | $1.50 | $54.90 |
| Public IPv4 | $0.005 per hour | $0 | $0.10 | $3.65 |
| Disk, 20 GB gp3 | $0.08 per GB-month | $1.60 | $1.60 | $1.60 |
| **Total (estimate)** | | **$1.60** | **$3.20** | **$60.15** |

- **CPU above the 30% baseline is extra.** At $0.05 per vCPU-hour (the published T3 rate; T3a to be confirmed at step A2), the worst case is $0.07 per hour, so $1.40 for 20 hours. It is charged when the server stops.
- **Bedrock is extra:** about $0.0004 per question (ADR-0017).
- **The Terraform state** is a few kilobytes on S3, and **images on GHCR** are free for public packages.
- **After `terraform destroy`:** only the state bucket is left.

## Alternatives

| Option | Why not now |
|---|---|
| **EKS** | $0.10 per hour for the control plane alone, about $73 per month, plus the servers. It cannot be paused, only deleted |
| **ECS Fargate with MSK and RDS** (the earlier proposal) | Always-on stores: the three-broker example on the MSK pricing page is about $455 per month for the brokers alone. It also drops the Helm chart |
| **Spot server** | It would save about $1 per month at 20 hours, and AWS can interrupt a demo |
| **ARM server** (`t4g.large`, $0.0672 per hour) | It saves $0.16 per month at 20 hours, and every image must also be built for ARM |
| **4 GiB server** | The platform alone used more than 3.2 GiB |
| **Docker Compose on the server** | Simpler, but it needs a second deployment description and loses `helm rollback` |

## Consequences

**Pros**
- A few dollars per month, and close to zero during a long break.
- The same chart on the laptop and on AWS.
- The first cluster that really enforces our NetworkPolicies.
- Real Terraform, OIDC, continuous delivery and rollback to show and to learn.

**Cons**
- One server: no high availability. If it fails, the demo is down until it is created again.
- Nobody else can open the demo without a tunnel, until step A6.
- A resume takes a few minutes. The time is not measured yet.
- `helm rollback` restores the code, not the database. Every migration must stay compatible with the previous version.

**Risks**
- **The NetworkPolicies have never been enforced.** One of them may block something the platform needs. Step A3 tests them, setup Jobs included.
- **IMDS.** A compromised fleet agent pod could use the server's role, which includes its SSM calls. With a hop limit of 2, pods outside our namespace (CoreDNS, the Gateway's controller) can also reach IMDS, because our policies do not cover them. The `security-reviewer` checks this before step A3 is done.
- **An abrupt shutdown** could damage a store. Step A2 turns on the kubelet's graceful node shutdown, and step A5 tests it.

This is a demo in the cloud, not a production service: the docs must say so (CLAUDE.md rule 8).

## Acceptance criteria

1. `terraform apply` creates the server, and `terraform destroy` removes everything except the state bucket.
2. No inbound port is open. The dashboard works through the tunnel.
3. The assistant gives a real Bedrock answer with no AWS key stored in the cluster or on GitHub.
4. A denied connection between two pods is really blocked.
5. The workflow deploys a chosen SHA and goes back to the previous one. A broken version rolls back by itself.
6. The server stops by itself. On another day, one command brings back the robots, the PostgreSQL and MongoDB data and the assistant. The resume time is written down.
7. The real cost of the first month is compared with the table above.

## Sources

Read on 2026-12-27: [EC2 on-demand prices](https://aws.amazon.com/ec2/pricing/on-demand/), [T3 servers](https://aws.amazon.com/ec2/instance-types/t3/), [unlimited mode](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-performance-instances-unlimited-mode-concepts.html), [EBS](https://aws.amazon.com/ebs/pricing/), [public IPv4](https://aws.amazon.com/vpc/pricing/), [EKS](https://aws.amazon.com/eks/pricing/), [MSK](https://aws.amazon.com/msk/pricing/), [stopped servers](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/ec2-instance-lifecycle.html), [Session Manager port forwarding](https://aws.amazon.com/blogs/mt/amazon-ec2-instance-port-forwarding-with-aws-systems-manager/), [k3s requirements](https://docs.k3s.io/installation/requirements), [k3s network policies](https://docs.k3s.io/networking/networking-services), [GitHub Packages billing](https://docs.github.com/en/billing/concepts/product-billing/github-packages), [helm upgrade](https://helm.sh/docs/helm/helm_upgrade/). The `t3a.large` and `t4g.large` prices were also read on [Vantage](https://instances.vantage.sh/aws/ec2/t3a.large).
