# syntax=docker/dockerfile:1
# Simulator image (ADR-0021 step K1). Build context: the repository root (uv workspace).
#   docker build -f robotics/python-simulator/Dockerfile -t robofleet/simulator:dev .
# Default command: the warehouse-1 scenario to stdout for 10 simulated seconds (no configuration
# needed). The cluster passes its own arguments, for example
#   scenarios/warehouse-1.yaml --sink kafka --duration-s 86400 --real-time-factor 1
# with SIM_API_* and KAFKA_BOOTSTRAP_SERVERS from the environment (see the README).

# Python 3.12 (ADR-0003) on Debian 13 slim and uv (the version of the repository's toolchain),
# both pinned by tag and index digest.
ARG PYTHON_IMAGE=python:3.12.16-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.13@sha256:b22461f453ec935bce4a4c3f81f6a0b108868936a28d19ba268187a561bb27af

FROM ${UV_IMAGE} AS uv

# ---------------------------------------------------------------------------------------------
# build: a virtual environment with only this package and its runtime dependencies, from uv.lock.
FROM ${PYTHON_IMAGE} AS build
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python3.12 \
    UV_PROJECT_ENVIRONMENT=/app/.venv
WORKDIR /src
# Third-party dependencies first (cached layer), then the package itself, not editable, so the
# runtime stage needs the virtual environment only. uv reads every workspace member's
# pyproject.toml to check the lockfile.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=packages/event-contracts/pyproject.toml,target=packages/event-contracts/pyproject.toml \
    --mount=type=bind,source=robotics/python-simulator/pyproject.toml,target=robotics/python-simulator/pyproject.toml \
    --mount=type=bind,source=services/fleet-agent/pyproject.toml,target=services/fleet-agent/pyproject.toml \
    --mount=type=bind,source=services/telemetry-worker/pyproject.toml,target=services/telemetry-worker/pyproject.toml \
    uv sync --frozen --no-dev --package robofleet-simulator --no-install-workspace
COPY pyproject.toml uv.lock ./
COPY packages/event-contracts/pyproject.toml packages/event-contracts/
COPY packages/event-contracts/gen/python packages/event-contracts/gen/python
COPY services/fleet-agent/pyproject.toml services/fleet-agent/
COPY services/telemetry-worker/pyproject.toml services/telemetry-worker/
COPY robotics/python-simulator/pyproject.toml robotics/python-simulator/
COPY robotics/python-simulator/src robotics/python-simulator/src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package robofleet-simulator --no-editable

# ---------------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="robofleet-simulator" \
      org.opencontainers.image.description="RoboFleet AI Stage A simulator (deterministic multi-robot telemetry)" \
      org.opencontainers.image.source="https://github.com/YanivBohbot/robofleet-ai" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
ENV PATH=/app/.venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
COPY --from=build --chown=0:0 /app/.venv /app/.venv
COPY --chown=0:0 robotics/python-simulator/scenarios /app/scenarios
USER 10001:10001
ENTRYPOINT ["robofleet-sim"]
CMD ["scenarios/warehouse-1.yaml", "--duration-s", "10", "--real-time-factor", "0"]
