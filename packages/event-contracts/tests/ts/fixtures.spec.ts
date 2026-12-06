// Contract tests (ADR-0005): every golden fixture must behave the same in TypeScript as in Python.
// Valid fixtures are accepted, and each invalid fixture is rejected.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import Ajv2020 from 'ajv/dist/2020';
import addFormats from 'ajv-formats';

const ROOT = join(__dirname, '..', '..');
const SCHEMAS = join(ROOT, 'schemas');
const EXAMPLES = join(ROOT, 'examples');

type Json = Record<string, unknown>;

function readJson(path: string): Json {
  return JSON.parse(readFileSync(path, 'utf8')) as Json;
}

function schemaId(schema: Json): string {
  const id = schema.$id;
  if (typeof id !== 'string') {
    throw new Error('every schema must declare a string $id');
  }
  return id;
}

/** Strict Ajv: unknown keywords, ambiguous types and similar schema mistakes are errors, not warnings. */
function buildValidator(): { ajv: Ajv2020; eventIds: Map<string, string> } {
  const ajv = new Ajv2020({ allErrors: true, strict: true });
  addFormats(ajv);
  ajv.addSchema(readJson(join(SCHEMAS, 'common.v1.schema.json')));
  ajv.addSchema(readJson(join(SCHEMAS, 'envelope.v1.schema.json')));
  const eventIds = new Map<string, string>();
  for (const file of readdirSync(join(SCHEMAS, 'events'))) {
    const schema = readJson(join(SCHEMAS, 'events', file));
    ajv.addSchema(schema);
    eventIds.set(file.replace('.v1.schema.json', ''), schemaId(schema));
  }
  return { ajv, eventIds };
}

/** Fixture names are `<event_type>.json` or `<event_type>--<case>.json`. */
function eventTypeOf(fixture: string): string {
  return fixture.replace(/\.json$/, '').split('--')[0] ?? '';
}

function fixtures(kind: 'valid' | 'invalid'): string[] {
  return readdirSync(join(EXAMPLES, kind))
    .filter((f) => f.endsWith('.json'))
    .sort();
}

const { ajv, eventIds } = buildValidator();

function validate(kind: 'valid' | 'invalid', fixture: string): boolean {
  const id = eventIds.get(eventTypeOf(fixture));
  if (id === undefined) {
    throw new Error(`no schema for fixture ${fixture}`);
  }
  const check = ajv.getSchema(id);
  if (check === undefined) {
    throw new Error(`schema ${id} did not compile`);
  }
  const result = check(readJson(join(EXAMPLES, kind, fixture)));
  if (typeof result !== 'boolean') {
    // Only `$async: true` schemas return a promise; the contracts must stay synchronous.
    throw new Error(`schema ${id} is async, which the contracts do not allow`);
  }
  return result;
}

describe('event contracts (Ajv 2020, strict)', () => {
  it('compiles every event schema', () => {
    expect(eventIds.size).toBe(6);
    for (const id of eventIds.values()) {
      expect(ajv.getSchema(id)).toBeDefined();
    }
  });

  it.each(fixtures('valid'))('accepts valid fixture %s', (fixture) => {
    expect(validate('valid', fixture)).toBe(true);
  });

  it.each(fixtures('invalid'))('rejects invalid fixture %s', (fixture) => {
    expect(validate('invalid', fixture)).toBe(false);
  });

  it('has fixtures on both sides', () => {
    expect(fixtures('valid').length).toBeGreaterThan(0);
    expect(fixtures('invalid').length).toBeGreaterThan(0);
  });
});
