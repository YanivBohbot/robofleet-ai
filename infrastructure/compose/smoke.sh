#!/usr/bin/env bash
# Smoke test for the local infrastructure (P1-03). Run after `pnpm infra:up`.
# Checks the properties we rely on, so they are verified instead of assumed:
#   - topics exist with the partitions and retention from ADR-0004 (and the telemetry DLQ, H4)
#   - Redis refuses unauthenticated clients and answers authenticated ones
#   - Postgres accepts queries as the application user
#   - MongoDB refuses unauthenticated reads (fleet agent store, ADR-0019)
#   - every published port is bound to 127.0.0.1 only (security baseline, ADR-0011)
set -euo pipefail

# Git Bash on Windows rewrites absolute container paths like /opt/... ; disable that.
export MSYS_NO_PATHCONV=1

# Native path for docker.exe on Windows (Git Bash `pwd -W`); plain pwd elsewhere.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && (pwd -W 2>/dev/null || pwd))"
COMPOSE=(docker compose --env-file "$ROOT/.env" -f "$ROOT/infrastructure/compose/compose.yaml" --profile infra)
failures=0

pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; failures=$((failures + 1)); }

# --- Kafka topics ---------------------------------------------------------------
describe="$("${COMPOSE[@]}" exec -T kafka /opt/kafka/bin/kafka-topics.sh \
  --bootstrap-server kafka:19092 --describe --topic robot.telemetry.v1 2>/dev/null || true)"
if grep -q 'PartitionCount: 3' <<<"$describe" && grep -q 'retention.ms=86400000' <<<"$describe"; then
  pass "kafka: robot.telemetry.v1 has 3 partitions and 24 h retention"
else
  fail "kafka: robot.telemetry.v1 missing or misconfigured"
fi

describe_dlq="$("${COMPOSE[@]}" exec -T kafka /opt/kafka/bin/kafka-topics.sh \
  --bootstrap-server kafka:19092 --describe --topic dlq.telemetry-ingest 2>/dev/null || true)"
if grep -q 'PartitionCount: 1' <<<"$describe_dlq" \
  && grep -q 'retention.ms=1209600000' <<<"$describe_dlq" \
  && grep -q 'cleanup.policy=delete' <<<"$describe_dlq" \
  && grep -q 'max.message.bytes=1100000' <<<"$describe_dlq" \
  && grep -q 'retention.bytes=536870912' <<<"$describe_dlq"; then
  pass "kafka: dlq.telemetry-ingest has 1 partition, 14 d / 512 MiB retention, delete, 1.1 MB records"
else
  fail "kafka: dlq.telemetry-ingest missing or misconfigured"
fi

auto_create="$("${COMPOSE[@]}" exec -T kafka /opt/kafka/bin/kafka-configs.sh \
  --bootstrap-server kafka:19092 --entity-type brokers --entity-name 1 --describe --all 2>/dev/null \
  | grep -E '^\s*auto.create.topics.enable=' || true)"
if grep -q 'auto.create.topics.enable=false' <<<"$auto_create"; then
  pass "kafka: topic auto-creation is disabled"
else
  fail "kafka: topic auto-creation should be disabled"
fi

# --- Redis -----------------------------------------------------------------------
# Only an explicit authentication error counts: any other failure must not pass silently.
noauth="$("${COMPOSE[@]}" exec -T -e REDISCLI_AUTH= redis redis-cli ping 2>&1 || true)"
if grep -qE 'NOAUTH|WRONGPASS' <<<"$noauth"; then
  pass "redis: refuses unauthenticated clients"
else
  fail "redis: expected an authentication error without a password, got: $noauth"
fi
authed="$("${COMPOSE[@]}" exec -T redis redis-cli ping 2>&1 || true)"
if grep -q PONG <<<"$authed"; then
  pass "redis: answers with the configured password"
else
  fail "redis: no PONG with the configured password"
fi

# --- Postgres --------------------------------------------------------------------
# The variables are meant to expand inside the container, not on the host.
# shellcheck disable=SC2016
pg="$("${COMPOSE[@]}" exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "select 1"' 2>&1 || true)"
if grep -qx 1 <<<"$pg"; then
  pass "postgres: accepts queries as the application user"
else
  fail "postgres: query failed"
fi

# --- MongoDB ----------------------------------------------------------------------
# Without credentials, a read must fail with an authorization error: auth is on.
mongo_noauth="$("${COMPOSE[@]}" exec -T mongo mongosh --quiet --eval 'db.getSiblingDB("admin").system.users.countDocuments()' 2>&1 || true)"
if grep -qiE 'requires authentication|Unauthorized' <<<"$mongo_noauth"; then
  pass "mongo: refuses unauthenticated reads"
else
  fail "mongo: expected an authentication error without credentials, got: $mongo_noauth"
fi

# --- Port bindings -----------------------------------------------------------------
for svc in kafka postgres redis mongo; do
  # Tolerate a stopped service: it must be reported as a failure, not abort the script.
  id="$("${COMPOSE[@]}" ps -q "$svc" 2>/dev/null || true)"
  bindings=""
  if [[ -n "$id" ]]; then
    bindings="$(docker inspect "$id" \
      --format '{{range $p, $b := .NetworkSettings.Ports}}{{range $b}}{{.HostIp}} {{end}}{{end}}' || true)"
  fi
  if [[ -n "$bindings" ]] && ! grep -qvE '^127\.0\.0\.1$' <<<"$(tr ' ' '\n' <<<"$bindings" | sed '/^$/d')"; then
    pass "$svc: published on 127.0.0.1 only"
  else
    fail "$svc: published on [$bindings], expected 127.0.0.1 only"
  fi
done

echo
if ((failures > 0)); then
  echo "$failures check(s) failed"
  exit 1
fi
echo "all infrastructure checks passed"
