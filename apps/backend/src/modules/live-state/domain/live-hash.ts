import { CONNECTIVITY_STATES, OPERATIONAL_STATUSES } from './live-state';

/**
 * The Redis read model `live:v1:robot:{robot_id}` (HASH), as HGETALL returns it. Contract:
 * packages/event-contracts/schemas/read-models/live.v1.schema.json (ADR-0005, ADR-0007 exception
 * A2). The telemetry worker is its single writer; the backend only reads it, and treats it as
 * untrusted input: every hash is validated before use.
 *
 * Why a hand-written validator and not Ajv: the backend does not depend on Ajv (only the contract
 * package's tests do), and adding it needs approval. The schema uses a small keyword set (type,
 * required, pattern, enum, format date-time). live-hash.contract.spec.ts checks that this file
 * mirrors the schema exactly (fields, order, required, patterns, enums, keywords) and that every
 * golden fixture gives the same verdict as Ajv and Pydantic. A schema change fails that test until
 * this file follows.
 */

/** Mirrors the generated `LiveRobotStateV1` (packages/event-contracts/gen/ts/read-models/live.v1.ts). */
export interface LiveHashV1 {
  connectivity?: (typeof CONNECTIVITY_STATES)[number];
  operational_status?: (typeof OPERATIONAL_STATUSES)[number];
  x_m?: string;
  y_m?: string;
  yaw_rad?: string;
  battery_percentage?: string;
  charging?: 'true' | 'false';
  temperature_c?: string;
  mission_id?: string;
  mission_progress_percent?: string;
  last_seen_at: string;
  last_sequence: string;
  /** Absent in hashes written before ADR-0018 (producer boot epoch): read it as "0". */
  last_boot_epoch?: string;
  updated_at: string;
}

type Field = keyof LiveHashV1;

/** Schema property order. */
export const LIVE_HASH_FIELDS = [
  'connectivity',
  'operational_status',
  'x_m',
  'y_m',
  'yaw_rad',
  'battery_percentage',
  'charging',
  'temperature_c',
  'mission_id',
  'mission_progress_percent',
  'last_seen_at',
  'last_sequence',
  'last_boot_epoch',
  'updated_at',
] as const satisfies readonly Field[];

export const LIVE_HASH_REQUIRED = [
  'last_sequence',
  'last_seen_at',
  'updated_at',
] as const satisfies readonly Field[];

/** Patterns, copied verbatim from the schemas (the drift test compares the strings). */
export const DECIMAL_PATTERN = '^-?(0|[1-9][0-9]*)([.][0-9]+)?([eE][-+]?[0-9]+)?$';
export const SEQUENCE_PATTERN = '^(0|[1-9][0-9]*)$';
export const UUID_PATTERN =
  '^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$';
export const TIMESTAMP_PATTERN =
  '^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]([.][0-9]{1,6})?Z$';

// `u`: JSON Schema patterns are ECMA-262 regular expressions, which Ajv compiles with `u` too.
const DECIMAL = new RegExp(DECIMAL_PATTERN, 'u');
const SEQUENCE = new RegExp(SEQUENCE_PATTERN, 'u');
const UUID = new RegExp(UUID_PATTERN, 'u');
const TIMESTAMP = new RegExp(TIMESTAMP_PATTERN, 'u');

/** The name of the failed rule (like an Ajv keyword), or null when the value is valid. */
type Check = (value: string) => string | null;

const oneOf =
  (values: readonly string[]): Check =>
  (value) =>
    values.includes(value) ? null : 'enum';

const matches =
  (pattern: RegExp): Check =>
  (value) =>
    pattern.test(value) ? null : 'pattern';

/**
 * Beyond the schema: the decimal pattern accepts `1e400`, which Number() turns into Infinity (and
 * JSON into null). A non-finite number is never a valid measurement (data-architecture.md: "never
 * NaN or inf"), so it makes the hash invalid.
 */
const decimal: Check = (value) => {
  if (!DECIMAL.test(value)) {
    return 'pattern';
  }
  return Number.isFinite(Number(value)) ? null : 'finite';
};

/** The pattern, plus the calendar check of the `date-time` format (no 30 February). */
const timestamp: Check = (value) => {
  if (!TIMESTAMP.test(value)) {
    return 'pattern';
  }
  const year = Number(value.slice(0, 4));
  const month = Number(value.slice(5, 7));
  const day = Number(value.slice(8, 10));
  // Day 0 of the next month is the last day of this one.
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
  return day <= daysInMonth ? null : 'format';
};

const CHECKS: Record<Field, Check> = {
  connectivity: oneOf(CONNECTIVITY_STATES),
  operational_status: oneOf(OPERATIONAL_STATUSES),
  x_m: decimal,
  y_m: decimal,
  yaw_rad: decimal,
  battery_percentage: decimal,
  charging: oneOf(['true', 'false']),
  temperature_c: decimal,
  mission_id: matches(UUID),
  mission_progress_percent: decimal,
  last_seen_at: timestamp,
  last_sequence: matches(SEQUENCE),
  last_boot_epoch: matches(SEQUENCE),
  updated_at: timestamp,
};

const REQUIRED: ReadonlySet<Field> = new Set(LIVE_HASH_REQUIRED);

export type LiveHashValidation =
  | { valid: true; hash: LiveHashV1 }
  /** `field: rule` items, in field order. Never the rejected values: they are untrusted data. */
  | { valid: false; problems: string[] };

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/**
 * Validates one HGETALL result against live.v1. Only own, known fields are read (never a spread of
 * the reply); unknown fields are ignored (tolerant reader) and not returned.
 */
export function validateLiveHash(raw: unknown): LiveHashValidation {
  if (!isObject(raw)) {
    return { valid: false, problems: ['(hash): type'] };
  }
  const problems: string[] = [];
  const hash: Partial<Record<Field, string>> = {};
  for (const field of LIVE_HASH_FIELDS) {
    if (!Object.hasOwn(raw, field)) {
      if (REQUIRED.has(field)) {
        problems.push(`${field}: required`);
      }
      continue;
    }
    const value = raw[field];
    const failed = typeof value === 'string' ? CHECKS[field](value) : 'type';
    if (failed !== null) {
      problems.push(`${field}: ${failed}`);
    } else if (typeof value === 'string') {
      hash[field] = value;
    }
  }
  if (problems.length > 0) {
    return { valid: false, problems };
  }
  // Every required field is present and every present field passed its check (enums included),
  // which is exactly what LiveHashV1 states.
  return { valid: true, hash: hash as LiveHashV1 };
}
