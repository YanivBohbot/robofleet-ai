# syntax=docker/dockerfile:1
# Fleet agent image (ADR-0021 step K1). Build context: the repository root (uv + pnpm workspaces).
#   docker build -f services/fleet-agent/Dockerfile -t robofleet/fleet-agent:dev .
# One image, three commands: robofleet-fleet-agent (default), robofleet-fleet-agent-db and
# robofleet-fleet-agent-mongo-db (the Kubernetes Jobs override the command).
#
# Layout contract: tools/incident_notes/mongodb.py computes the MongoDB MCP server's path from its own file,
# parents[4] / "mcp-servers/mongodb/node_modules/mongodb-mcp-server/dist/esm/index.js". The image
# keeps the source tree at /app/services/fleet-agent (editable install) and puts a real (not
# symlinked) node_modules next to it, so that path resolves. It also ships the Node.js binary.

ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af
# Same Debian release (trixie) as the Python image, so the node binary finds its glibc/libstdc++.
ARG NODE_IMAGE=node:24.24.0-trixie-slim@sha256:dba4ec110a0d6a2f5c030319586a231e634325e344b80577e25f9cbf303aa6f7

FROM ${UV_IMAGE} AS uv
FROM ${NODE_IMAGE} AS node

# ---------------------------------------------------------------------------------------------
# mcp: the pinned mongodb-mcp-server (pnpm lockfile, workspace overrides included) as a
# self-contained folder.
FROM ${NODE_IMAGE} AS mcp
WORKDIR /repo
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:$PATH \
    CI=true
RUN --mount=type=cache,target=/root/.npm npm install --global pnpm@12.23.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml ./
COPY services/fleet-agent/mcp-servers/mongodb/package.json services/fleet-agent/mcp-servers/mongodb/
# --ignore-scripts: see apps/backend/Dockerfile (root `prepare` = lefthook, needs git).
RUN --mount=type=cache,target=/pnpm/store \
    pnpm install --frozen-lockfile --prod --ignore-scripts \
      --filter @robofleet/fleet-agent-mongodb-mcp --store-dir /pnpm/store \
 && pnpm --filter @robofleet/fleet-agent-mongodb-mcp deploy --prod --ignore-scripts \
      --store-dir /pnpm/store /out/mongodb \
 && test -f /out/mongodb/node_modules/mongodb-mcp-server/dist/esm/index.js

# ---------------------------------------------------------------------------------------------
# build: the virtual environment, editable for our workspace packages (see the layout contract).
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
# Same absolute path as the runtime stage: the editable installs record it in .pth files.
WORKDIR /app
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=packages/event-contracts/pyproject.toml,target=packages/event-contracts/pyproject.toml \
    --mount=type=bind,source=robotics/python-simulator/pyproject.toml,target=robotics/python-simulator/pyproject.toml \
    --mount=type=bind,source=services/fleet-agent/pyproject.toml,target=services/fleet-agent/pyproject.toml \
    --mount=type=bind,source=services/telemetry-worker/pyproject.toml,target=services/telemetry-worker/pyproject.toml \
    uv sync --frozen --no-dev --package robofleet-fleet-agent --no-install-workspace
COPY pyproject.toml uv.lock ./
COPY packages/event-contracts/pyproject.toml packages/event-contracts/
COPY packages/event-contracts/gen/python packages/event-contracts/gen/python
COPY robotics/python-simulator/pyproject.toml robotics/python-simulator/
COPY services/telemetry-worker/pyproject.toml services/telemetry-worker/
COPY services/fleet-agent/pyproject.toml services/fleet-agent/
COPY services/fleet-agent/src services/fleet-agent/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package robofleet-fleet-agent

# ---------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="robofleet-fleet-agent" \
      org.opencontainers.image.description="RoboFleet AI read-only fleet agent (Strands + Amazon Bedrock) with the MongoDB MCP server" \
      org.opencontainers.image.source="https://github.com/YanivBohbot/robofleet-ai" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
# Node.js runs the MongoDB MCP server (stdio child process). Only the binary is needed.
COPY --from=node /usr/local/bin/node /usr/local/bin/node
WORKDIR /app
COPY --from=build --chown=0:0 /app/.venv /app/.venv
COPY --from=build --chown=0:0 /app/packages/event-contracts/gen/python /app/packages/event-contracts/gen/python
COPY --from=build --chown=0:0 /app/services/fleet-agent/src /app/services/fleet-agent/src
COPY --from=mcp --chown=0:0 /out/mongodb/package.json /app/services/fleet-agent/mcp-servers/mongodb/package.json
COPY --from=mcp --chown=0:0 /out/mongodb/node_modules /app/services/fleet-agent/mcp-servers/mongodb/node_modules
# The conversation memory needs a writable folder (an absolute path; Kubernetes mounts a PVC
# there in K6). The code and the dependencies stay owned by root, read-only for the app user.
RUN mkdir -p /var/lib/fleet-agent/memory && chown -R 10001:10001 /var/lib/fleet-agent
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    FLEET_AGENT_MEMORY_DIR=/var/lib/fleet-agent/memory
USER 10001:10001
EXPOSE 8100
CMD ["robofleet-fleet-agent"]
