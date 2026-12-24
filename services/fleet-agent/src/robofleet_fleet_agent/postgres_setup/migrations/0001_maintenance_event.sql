-- Migration 0001 of the fleet agent's OWN schema `fleet_agent` (applied by postgres_setup/apply.py).
--
-- Role in the architecture: the agent is the single writer of this schema (CLAUDE.md constraint
-- 4). It never reads or writes the backend's schemas, and the backend never reads this one: the
-- services share the PostgreSQL instance in development, not tables (ADR-0003, ADR-0007).
-- Applied as the schema owner; the running agent reads as `fleet_agent_reader`, which
-- postgres_setup/reader_role.py creates after this file with USAGE on the schema and SELECT on this table only.
--
-- Idempotent: safe to run again.

CREATE SCHEMA IF NOT EXISTS fleet_agent;

CREATE TABLE IF NOT EXISTS fleet_agent.maintenance_event (
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    robot_id      text        NOT NULL CHECK (robot_id ~ '^rbt-[a-z0-9-]{1,40}$'),
    occurred_at   timestamptz NOT NULL,
    kind          text        NOT NULL CHECK (kind IN (
                      'inspection', 'battery_replacement', 'motor_service',
                      'firmware_update', 'calibration', 'repair')),
    summary       text        NOT NULL CHECK (char_length(summary) BETWEEN 1 AND 500),
    performed_by  text        NOT NULL CHECK (char_length(performed_by) BETWEEN 1 AND 64),
    demo_data     boolean     NOT NULL DEFAULT false,
    created_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (robot_id, occurred_at, kind)
);

CREATE INDEX IF NOT EXISTS maintenance_event_robot_time
    ON fleet_agent.maintenance_event (robot_id, occurred_at DESC);
