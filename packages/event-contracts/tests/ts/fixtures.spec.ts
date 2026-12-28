// Contract tests (ADR-0005): every golden fixture must behave the same in TypeScript as in Python.
// Valid fixtures are accepted, and each invalid fixture is rejected.
import { readdirSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

import Ajv2020 from 'ajv/dist/2020';
import addFormats from 'ajv-formats';

const ROOT = join(__dirname, '..', '..');
const SCHEMAS = join(ROOT, 'schemas');
const EXAMPLES = join(ROOT, 'examples');

/**
 * Fixture folder (under examples/) -> schema folder (under schemas/). Fixture names are
 * `<name>.json` or `<name>--<case>.json`; `<name>` picks `<name>.v1.schema.json`, or
 * `<name>.schema.json` when the name already carries the version (read models).
 */
const GROUPS = [
  { fixtures: '', schemas: 'events' },
  { fixtures: 'read-models', schemas: 'read-models' },
  { fixtures: 'robot-channel', schemas: 'robot-channel' },
] as const;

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
function buildValidator(): { ajv: Ajv2020; schemaIds: Map<string, string> } {
  const ajv = new Ajv2020({ allErrors: true, strict: true });
  addFormats(ajv);
  ajv.addSchema(readJson(join(SCHEMAS, 'common.v1.schema.json')));
  ajv.addSchema(readJson(join(SCHEMAS, 'envelope.v1.schema.json')));
  // Key: `<schema folder>/<schema file>`.
  const schemaIds = new Map<string, string>();
  for (const { schemas } of GROUPS) {
    for (const file of readdirSync(join(SCHEMAS, schemas))) {
      const schema = readJson(join(SCHEMAS, schemas, file));
      ajv.addSchema(schema);
      schemaIds.set(`${schemas}/${file}`, schemaId(schema));
    }
  }
  return { ajv, schemaIds };
}

/** A fixture path relative to examples/, e.g. `valid/robot.connected.json`. */
function fixtures(kind: 'valid' | 'invalid'): string[] {
  return GROUPS.flatMap(({ fixtures: folder }) =>
    readdirSync(join(EXAMPLES, folder, kind))
      .filter((f) => f.endsWith('.json'))
      .map((f) => [folder, kind, f].filter(Boolean).join('/')),
  ).sort();
}

const { ajv, schemaIds } = buildValidator();

function schemaIdFor(fixture: string): string {
  const parts = fixture.split('/');
  const name = (parts.at(-1) ?? '').replace(/\.json$/, '').split('--')[0] ?? '';
  const group = GROUPS.find((g) => g.fixtures === (parts.length === 3 ? parts[0] : ''));
  if (group === undefined) {
    throw new Error(`no schema folder for fixture ${fixture}`);
  }
  const id =
    schemaIds.get(`${group.schemas}/${name}.schema.json`) ??
    schemaIds.get(`${group.schemas}/${name}.v1.schema.json`);
  if (id === undefined) {
    throw new Error(`no schema for fixture ${fixture}`);
  }
  return id;
}

function validate(fixture: string): boolean {
  const id = schemaIdFor(fixture);
  const check = ajv.getSchema(id);
  if (check === undefined) {
    throw new Error(`schema ${id} did not compile`);
  }
  const result = check(readJson(join(EXAMPLES, fixture)));
  if (typeof result !== 'boolean') {
    // Only `$async: true` schemas return a promise; the contracts must stay synchronous.
    throw new Error(`schema ${id} is async, which the contracts do not allow`);
  }
  return result;
}

describe('event contracts (Ajv 2020, strict)', () => {
  it('compiles every schema', () => {
    expect(schemaIds.size).toBe(13);
    for (const id of schemaIds.values()) {
      expect(ajv.getSchema(id)).toBeDefined();
    }
  });

  it.each(fixtures('valid'))('accepts valid fixture %s', (fixture) => {
    expect(validate(fixture)).toBe(true);
  });

  it.each(fixtures('invalid'))('rejects invalid fixture %s', (fixture) => {
    expect(validate(fixture)).toBe(false);
  });

  it('has fixtures on both sides', () => {
    expect(fixtures('valid').length).toBeGreaterThan(0);
    expect(fixtures('invalid').length).toBeGreaterThan(0);
  });
});
