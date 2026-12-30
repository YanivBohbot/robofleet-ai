# RoboFleet AI diagrams

Fifteen diagrams that explain RoboFleet AI from end to end: the platform, its data flow, its users, how it runs, and the Strands fleet agent (how a question is answered, how the agent is built and how it is protected).

Each page has a static SVG drawn with [archify](https://github.com/tt-a1i/archify), a Mermaid version that GitHub renders, the files it was checked against, and status notes. Every element was checked against the code at commit `d205db3`. **Implemented** parts are drawn as built; parts that are only designed are labelled **Proposed**. The interactive HTML viewer next to each page adds dark/light themes and source links on every box (download it and open it in a browser).

## Reading order

### The platform

| # | Diagram | What it answers |
|---|---|---|
| 1 | [System overview](01-system-overview.md) | Which services, stores and ports make up RoboFleet AI, and what is still Proposed? |
| 2 | [Telemetry flow](02-telemetry-flow.md) | How does one measurement travel from a simulated robot to the screen? |
| 3 | [Login, JWT and roles](03-auth-and-roles.md) | How does a user log in, and what does each of the five roles see? |
| 4 | [Use cases](04-use-cases.md) | Who can do what, and what is refused (an AI never controls a robot)? |
| 5 | [Local deployment](05-deployment-local.md) | What runs in Docker, what runs on the host, and on which loopback ports? |

### Kubernetes (kind + Helm, commit `d81fa13`)

| # | Diagram | What it answers |
|---|---|---|
| 11 | [Kubernetes deployment](11-deployment-kubernetes.md) | How does the same platform run as pods in a local kind cluster, behind one Gateway? |
| 12 | [Helm install](12-helm-install.md) | What happens, in which order, when the chart is installed or upgraded? |
| 13 | [Assistant request in the cluster](13-assistant-request.md) | How does one chat question travel through the Gateway, the agent, the backend and Bedrock? |
| 14 | [NetworkPolicies](14-network-policies.md) | Which pod may talk to which, on which port (written, not enforced on the laptop)? |
| 15 | [Helm chart structure](15-helm-chart.md) | Which file of the chart creates what? |

### The Strands fleet agent

| # | Diagram | What it answers |
|---|---|---|
| 6 | [Request flow](06-agent-request-flow.md) | What happens to one question, from the bearer token to the answer, and where can it be stopped? |
| 7 | [Components](07-agent-components.md) | How is the agent built, folder by folder, and which Strands concepts does each part use? |
| 8 | [Security layers](08-agent-security.md) | Which protections does the agent have, what does each block, and what risks remain? |
| 9 | [Architecture overview](09-fleet-agent-architecture.svg) (SVG only, commit `8c85d9b`) | What surrounds the agent: checks, guardrail, hooks, tools, memory, the data sources and the one write path? |
| 10 | [Question and approval flow](10-fleet-agent-approval-flow.svg) (SVG only, commit `8c85d9b`) | How does a question get answered, and how does a maintenance proposal get approved by a human before anything is written? **Changed on 2026-12-30:** the token check is now `GET /api/v1/auth/me` (the user and their role), and only a maintenance engineer or an administrator is offered a proposal; the picture still shows `GET /robots?limit=1` |

## The rules every diagram shows

- An LLM never controls a robot: the agent's tools are read-only, and control requests are refused.
- Kafka is never in the motion-control loop (ADR-0008).
- Every store has a single writer; the Redis `live:v1` read model is the documented exception (ADR-0007).
- Safety is simulated only, never certified.

Decisions behind the diagrams: [ADRs](../architecture/adr/README.md). Full design: [system design](../architecture/system-design.md).
