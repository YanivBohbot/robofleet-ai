// Contract tests (ADR-0005) of the backend's live.v1 reader against the shared contract package:
// - every golden fixture behaves here as it does in the Ajv and Pydantic suites;
// - the hand-written validator (live-hash.ts) mirrors live.v1.schema.json exactly. The backend
//   does not depend on Ajv, so this drift check is what ties the validator to the schema: a schema
//   change (new field, new pattern, new enum value, new keyword) fails here until live-hash.ts is
//   updated with it.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import {
  DECIMAL_PATTERN,
  LIVE_HASH_FIELDS,
  LIVE_HASH_REQUIRED,
  SEQUENCE_PATTERN,
  TIMESTAMP_PATTERN,
  UUID_PATTERN,
  validateLiveHash,
} from './live-hash';
import { CONNECTIVITY_STATES, OPERATIONAL_STATUSES, toRobotLiveState } from './live-state';

const CONTRACTS = join(
  __dirname,
  '..',
  '..',
  '..',
  '..',
  '..',
  '..',
  'packages',
  'event-contracts',
);
const SCHEMAS = join(CONTRACTS, 'schemas');
const FIXTURES = join(CONTRACTS, 'examples', 'read-models');

type Json = Record<string, unknown>;

function readJson(path: string): unknown {
  return JSON.parse(readFileSync(path, 'utf8'));
}

function asRecord(value: unknown): Json {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new Error('expected a JSON object');
  }
  return value as Json;
}

function fixtures(kind: 'valid' | 'invalid'): string[] {
  return readdirSync(join(FIXTURES, kind))
    .filter((f) => f.startsWith('live.v1') && f.endsWith('.json'))
    .sort();
}

const liveSchema = asRecord(readJson(join(SCHEMAS, 'read-models', 'live.v1.schema.json')));
const commonDefs = asRecord(asRecord(readJson(join(SCHEMAS, 'common.v1.schema.json'))).$defs);
const properties = asRecord(liveSchema.properties);

/** The property's schema, with a `../common.v1.schema.json#/$defs/X` reference resolved. */
function resolved(field: string): Json {
  const property = asRecord(properties[field]);
  const ref = property.$ref;
  if (ref === undefined) {
    return property;
  }
  const match =
    typeof ref === 'string'
      ? /^\.\.\/common\.v1\.schema\.json#\/\$defs\/([A-Za-z0-9]+)$/.exec(ref)
      : null;
  if (match?.[1] === undefined) {
    throw new Error(`unsupported $ref in ${field}`);
  }
  // Keywords next to $ref (description) apply too, as in draft 2020-12.
  const siblings = Object.fromEntries(Object.entries(property).filter(([key]) => key !== '$ref'));
  return { ...asRecord(commonDefs[match[1]]), ...siblings };
}

describe('live.v1 contract fixtures', () => {
  it('has fixtures on both sides', () => {
    expect(fixtures('valid').length).toBeGreaterThan(0);
    expect(fixtures('invalid').length).toBeGreaterThan(0);
  });

  it.each(fixtures('valid'))('accepts and maps the valid fixture %s', (file) => {
    const result = validateLiveHash(readJson(join(FIXTURES, 'valid', file)));

    expect(result.valid).toBe(true);
    if (result.valid) {
      const state = toRobotLiveState(
        'rbt-sim-amr-0001',
        result.hash,
        new Date(result.hash.updated_at),
      );
      expect(state.robotId).toBe('rbt-sim-amr-0001');
      expect(state.lastSeenAt).toBe(result.hash.last_seen_at);
      for (const value of [state.batteryPercentage, state.temperatureC, state.pose?.xM]) {
        expect(value === null || value === undefined || Number.isFinite(value)).toBe(true);
      }
    }
  });

  it.each(fixtures('invalid'))('rejects the invalid fixture %s', (file) => {
    expect(validateLiveHash(readJson(join(FIXTURES, 'invalid', file))).valid).toBe(false);
  });
});

describe('live-hash.ts mirrors live.v1.schema.json (drift guard)', () => {
  it('uses only the keywords the hand-written validator implements', () => {
    expect(Object.keys(liveSchema).sort()).toEqual(
      ['$id', '$schema', 'description', 'properties', 'required', 'title', 'type'].sort(),
    );
    expect(liveSchema.type).toBe('object');
    const supported = new Set(['type', 'pattern', 'enum', 'format', 'description']);
    for (const field of Object.keys(properties)) {
      for (const keyword of Object.keys(resolved(field))) {
        expect({ field, keyword, supported: supported.has(keyword) }).toEqual({
          field,
          keyword,
          supported: true,
        });
      }
    }
  });

  it('has the same fields, in the same order, and the same required list', () => {
    expect(Object.keys(properties)).toEqual([...LIVE_HASH_FIELDS]);
    expect(liveSchema.required).toEqual([...LIVE_HASH_REQUIRED]);
  });

  it('types every field as a string', () => {
    for (const field of LIVE_HASH_FIELDS) {
      expect({ field, type: resolved(field).type }).toEqual({ field, type: 'string' });
    }
  });

  it('uses the same patterns', () => {
    const expected: Record<string, string> = {
      x_m: DECIMAL_PATTERN,
      y_m: DECIMAL_PATTERN,
      yaw_rad: DECIMAL_PATTERN,
      battery_percentage: DECIMAL_PATTERN,
      temperature_c: DECIMAL_PATTERN,
      mission_progress_percent: DECIMAL_PATTERN,
      mission_id: UUID_PATTERN,
      last_seen_at: TIMESTAMP_PATTERN,
      updated_at: TIMESTAMP_PATTERN,
      last_sequence: SEQUENCE_PATTERN,
      last_boot_epoch: SEQUENCE_PATTERN,
    };
    for (const field of LIVE_HASH_FIELDS) {
      expect({ field, pattern: resolved(field).pattern }).toEqual({
        field,
        pattern: expected[field],
      });
    }
  });

  it('uses the same enums', () => {
    const expected: Record<string, readonly string[]> = {
      connectivity: CONNECTIVITY_STATES,
      operational_status: OPERATIONAL_STATUSES,
      charging: ['true', 'false'],
    };
    for (const field of LIVE_HASH_FIELDS) {
      expect({ field, enum: resolved(field).enum }).toEqual({ field, enum: expected[field] });
    }
  });

  it('checks the date-time format exactly on the timestamp fields', () => {
    const withFormat = LIVE_HASH_FIELDS.filter((f) => resolved(f).format !== undefined);
    expect(withFormat).toEqual(['last_seen_at', 'updated_at']);
    for (const field of withFormat) {
      expect(resolved(field).format).toBe('date-time');
    }
  });
});
