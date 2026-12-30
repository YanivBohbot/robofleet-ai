# syntax=docker/dockerfile:1
# Dashboard image (ADR-0021 step K1). Build context: the repository root (pnpm workspace).
#   docker build -f apps/dashboard/Dockerfile -t robofleet/frontend:dev .
# Static files served by unprivileged nginx on 8080, with a single-page-app fallback.

ARG NODE_IMAGE=node:24.24.0-trixie-slim@sha256:dba4ec110a0d6a2f5c030319586a231e634325e344b80577e25f9cbf303aa6f7
# nginx's own unprivileged build (runs as uid 101), stable line. Since 1.30.6 it is published as
# nginx/nginx-unprivileged (Docker Hub and ghcr.io, same digest), no longer nginxinc/.
ARG NGINX_IMAGE=nginx/nginx-unprivileged:1.30.9-alpine@sha256:4d4a6da0f8f556d28219a23cf9560936a6c340575989adb5446e56847bf74829

# ---------------------------------------------------------------------------------------------
FROM ${NODE_IMAGE} AS build
WORKDIR /repo
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:$PATH \
    CI=true
RUN --mount=type=cache,target=/root/.npm npm install --global pnpm@12.23.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json ./
COPY apps/dashboard/package.json apps/dashboard/
# --ignore-scripts: see apps/backend/Dockerfile (root `prepare` = lefthook, needs git).
RUN --mount=type=cache,target=/pnpm/store \
    pnpm install --frozen-lockfile --ignore-scripts --filter @robofleet/frontend --store-dir /pnpm/store
COPY apps/dashboard/ apps/dashboard/
# `build` = tsc (type check) + vite build -> apps/dashboard/dist
RUN pnpm --filter @robofleet/frontend build

# ---------------------------------------------------------------------------------------------
FROM ${NGINX_IMAGE} AS runtime
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="robofleet-frontend" \
      org.opencontainers.image.description="RoboFleet AI dashboard (static files on unprivileged nginx)" \
      org.opencontainers.image.source="https://github.com/YanivBohbot/robofleet-ai" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
COPY --chown=0:0 apps/dashboard/nginx/default.conf /etc/nginx/conf.d/default.conf
COPY --from=build --chown=0:0 /repo/apps/dashboard/dist/ /usr/share/nginx/html/
# The base image's non-root nginx user, by number (Kubernetes runAsNonRoot checks a numeric uid).
USER 101:101
EXPOSE 8080
