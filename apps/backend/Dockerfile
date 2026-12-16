# syntax=docker/dockerfile:1
# Backend images (ADR-0021 step K1). Build context: the repository root (pnpm workspace).
#   docker build -f apps/backend/Dockerfile --target runtime -t robofleet/backend:dev .
#   docker build -f apps/backend/Dockerfile --target migrate -t robofleet/backend-migrate:dev .
# No secret enters the image: configuration comes from the environment at run time.

# Node 24 LTS on Debian 13 (trixie) slim, pinned by tag and index digest (Docker Hub official image).
ARG NODE_IMAGE=node:24.24.0-trixie-slim@sha256:dba4ec110a0d6a2f5c030319586a231e634325e344b80577e25f9cbf303aa6f7

# ---------------------------------------------------------------------------------------------
# build: install the workspace (frozen lockfile), generate the Prisma Client, compile, then
# assemble two self-contained folders with `pnpm deploy` (real node_modules, no workspace links).
FROM ${NODE_IMAGE} AS build
WORKDIR /repo
ENV PNPM_HOME=/pnpm \
    PATH=/pnpm:$PATH \
    CI=true
# The exact pnpm of the root package.json `packageManager` field.
RUN --mount=type=cache,target=/root/.npm npm install --global pnpm@12.23.0
COPY package.json pnpm-lock.yaml pnpm-workspace.yaml tsconfig.base.json ./
COPY apps/backend/package.json apps/backend/
# --ignore-scripts: the only script left once `allowBuilds` denies the dependency scripts is the
# root `prepare` (lefthook install), which needs git and has no place in an image.
RUN --mount=type=cache,target=/pnpm/store \
    pnpm install --frozen-lockfile --ignore-scripts --filter @robofleet/backend --store-dir /pnpm/store
COPY apps/backend/ apps/backend/
# `build` = prisma generate (client compiled into dist/) + tsc. It also compiles dist/seed.js.
RUN pnpm --filter @robofleet/backend build
# runtime deps only, then the full set (the migrate target needs the Prisma CLI, a devDependency).
RUN --mount=type=cache,target=/pnpm/store \
    pnpm --filter @robofleet/backend deploy --prod --ignore-scripts --store-dir /pnpm/store /out/runtime \
 && pnpm --filter @robofleet/backend deploy --ignore-scripts --store-dir /pnpm/store /out/migrate \
 && for d in /out/runtime /out/migrate; do rm -rf "$d/dist" && cp -r apps/backend/dist "$d/dist"; done \
 && rm -rf /out/runtime/prisma /out/runtime/prisma.config.ts /out/runtime/src /out/runtime/test \
 && rm -rf /out/migrate/src /out/migrate/test
# The schema engine (used by `prisma migrate`) is not installed by the lockfile install
# (`allowBuilds: '@prisma/engines': false`); fetch it now, not at run time in the cluster.
# @prisma/engines is a transitive dependency, so it sits in the virtual store, not at the top.
WORKDIR /out/migrate
RUN engines="$(echo node_modules/.pnpm/@prisma+engines@*/node_modules/@prisma/engines)" \
 && node "$engines/scripts/postinstall.js" \
 && ls -1 "$engines"/schema-engine-debian-*

# ---------------------------------------------------------------------------------------------
# runtime: the API server. Listens on BACKEND_HOST:BACKEND_PORT (the cluster sets 0.0.0.0).
FROM ${NODE_IMAGE} AS runtime
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="robofleet-backend" \
      org.opencontainers.image.description="RoboFleet AI NestJS backend (modular monolith)" \
      org.opencontainers.image.source="https://github.com/YanivBohbot/robofleet-ai" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
ENV NODE_ENV=production
WORKDIR /app
COPY --from=build --chown=0:0 /out/runtime/ ./
USER 10001:10001
EXPOSE 3000
CMD ["node", "dist/main.js"]

# ---------------------------------------------------------------------------------------------
# migrate: one-shot Job image. Applies the committed Prisma migrations, then the idempotent seed.
# Needs DATABASE_URL and the SEED_* variables (see .env.example).
FROM ${NODE_IMAGE} AS migrate
ARG VCS_REF=unknown
LABEL org.opencontainers.image.title="robofleet-backend-migrate" \
      org.opencontainers.image.description="RoboFleet AI Prisma migrations and seed (one-shot Job)" \
      org.opencontainers.image.source="https://github.com/YanivBohbot/robofleet-ai" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="UNLICENSED"
ENV NODE_ENV=production
WORKDIR /app
COPY --from=build --chown=0:0 /out/migrate/ ./
USER 10001:10001
CMD ["sh", "-c", "node_modules/.bin/prisma migrate deploy && node dist/seed.js"]
