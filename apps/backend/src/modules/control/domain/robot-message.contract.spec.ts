// Contract tests (ADR-0005) of the robot channel messages against the shared contract package. The
// backend does not depend on Ajv, so robot-message.ts validates by hand; this file ties it to the
// JSON Schemas: every golden fixture gets the Ajv/Pydantic verdict, and a schema change (field, enum
// value, pattern, limit) fails here until the validator follows.
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';

import { COMMAND_TYPES, toCommandMessage, type RobotCommand } from './robot-command';
import {
  COMMAND_REJECTION_REASONS,
  InvalidRobotMessageError,
  MAX_ROBOTS_PER_HELLO,
  MISSION_FAILURE_REASONS,
  MISSION_OUTCOMES,
  ROBOT_ID_PATTERN,
  UUID_PATTERN,
  parseRobotMessage,
} from './robot-message';

const CONTRACTS = resolve(__dirname, '../../../../../../packages/event-contracts');
const FIXTURES = join(CONTRACTS, 'examples', 'robot-channel');

type Json = Record<string, unknown>;

function readJson(...path: string[]): unknown {
  return JSON.parse(readFileSync(join(CONTRACTS, ...path), 'utf8'));
}

const schema = (name: string) =>
  readJson('schemas', 'robot-channel', `${name}.v1.schema.json`) as {
    required: string[];
    properties: Json;
  };

/** The value at a path of keys inside a schema. */
function at(value: unknown, ...keys: (string | number)[]): unknown {
  return keys.reduce<unknown>((current, key) => (current as Json)[key], value);
}

/** Fixture file name prefix -> name of the WebSocket event. */
const INCOMING = {
  'hello.v1': 'hello',
  'command.result.v1': 'command_result',
  'mission.finished.v1': 'mission_finished',
};

function incomingFixtures(kind: 'valid' | 'invalid'): [string, string][] {
  return Object.entries(INCOMING).flatMap(([prefix, event]) =>
    readdirSync(join(FIXTURES, kind))
      .filter((file) => file.startsWith(`${prefix}--`))
      .map((file): [string, string] => [file, event]),
  );
}

function parseFixture(kind: string, file: string, event: string) {
  const data = readJson('examples', 'robot-channel', kind, file);
  return parseRobotMessage(JSON.stringify({ event, data }));
}

describe('robot channel fixtures', () => {
  it.each(incomingFixtures('valid'))('accepts %s', (file, event) => {
    expect(parseFixture('valid', file, event).event).toBe(event);
  });

  it.each(incomingFixtures('invalid'))('rejects %s', (file, event) => {
    expect(() => parseFixture('invalid', file, event)).toThrow(InvalidRobotMessageError);
  });

  it('covers the three incoming messages on both sides', () => {
    for (const kind of ['valid', 'invalid'] as const) {
      expect(new Set(incomingFixtures(kind).map(([, event]) => event)).size).toBe(3);
    }
  });

  const missionId = '0193b0a0-0000-7000-8000-0000000000aa';
  const commands: [string, RobotCommand][] = [
    ['start-mission', { type: 'START_MISSION', missionId, target: { xM: 30, yM: 20 } }],
    ['cancel-mission', { type: 'CANCEL_MISSION', missionId }],
    ['emergency-stop', { type: 'EMERGENCY_STOP' }],
    ['reset-emergency-stop', { type: 'RESET_EMERGENCY_STOP' }],
  ];

  it.each(commands)('writes the outgoing command exactly like command.v1--%s', (name, command) => {
    const message = toCommandMessage({
      commandId: '0193b0a0-0000-7000-8000-000000000001',
      robotId: 'rbt-sim-amr-0001',
      command,
      expiresAt: new Date('2026-12-28T10:00:02.000Z'),
    });

    expect(JSON.parse(message)).toEqual({
      event: 'command',
      data: readJson('examples', 'robot-channel', 'valid', `command.v1--${name}.json`),
    });
  });
});

describe('robot-message.ts mirrors the schemas (drift guard)', () => {
  const hello = schema('hello');
  const result = schema('command.result');
  const finished = schema('mission.finished');
  const command = schema('command');
  const robot = at(hello.properties, 'robots', 'items');
  const lastMission = at(robot, 'properties', 'last_mission', 'anyOf', 0);

  it('knows the same fields, all of them required', () => {
    const expected: [unknown, string[]][] = [
      [hello, ['robots']],
      [robot, ['robot_id', 'emergency_stopped', 'active_mission_id', 'last_mission']],
      [lastMission, ['mission_id', 'outcome', 'reason']],
      [result, ['command_id', 'robot_id', 'result', 'reason']],
      [finished, ['mission_id', 'robot_id', 'outcome', 'reason']],
    ];
    for (const [object, fields] of expected) {
      expect(Object.keys(at(object, 'properties') as Json).sort()).toEqual([...fields].sort());
      expect([...(at(object, 'required') as string[])].sort()).toEqual([...fields].sort());
    }
  });

  it('knows the fields of a command: only session_id is optional', () => {
    const required = ['command_id', 'robot_id', 'type', 'expires_at', 'mission_id', 'target'];
    expect(command.required).toEqual(required);
    expect(Object.keys(command.properties)).toEqual([...required, 'session_id']);
  });

  it('has the same enums', () => {
    expect(at(command, 'properties', 'type', 'enum')).toEqual([...COMMAND_TYPES]);
    expect(at(result, 'properties', 'result', 'enum')).toEqual(['ACCEPTED', 'REJECTED']);
    expect(at(result, 'properties', 'reason', 'anyOf', 0, 'enum')).toEqual([
      ...COMMAND_REJECTION_REASONS,
    ]);
    for (const mission of [lastMission, finished]) {
      expect(at(mission, 'properties', 'outcome', 'enum')).toEqual([...MISSION_OUTCOMES]);
      expect(at(mission, 'properties', 'reason', 'anyOf', 0, 'enum')).toEqual([
        ...MISSION_FAILURE_REASONS,
      ]);
    }
  });

  it('has the same patterns and the same limit of robots', () => {
    const common = readJson('schemas', 'common.v1.schema.json');
    expect(at(common, '$defs', 'RobotId', 'pattern')).toBe(ROBOT_ID_PATTERN.source);
    expect(at(common, '$defs', 'Uuid', 'pattern')).toBe(UUID_PATTERN.source);
    expect(at(hello.properties, 'robots', 'minItems')).toBe(1);
    expect(at(hello.properties, 'robots', 'maxItems')).toBe(MAX_ROBOTS_PER_HELLO);
  });
});
