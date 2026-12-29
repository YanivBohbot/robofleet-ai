// Contract tests (ADR-0005) of the robot channel messages against the shared contract package. The
// backend does not depend on Ajv, so robot-message.ts validates by hand; this file ties it to the
// JSON Schemas: every golden fixture gets the Ajv/Pydantic verdict, and a schema change (field, enum
// value, pattern, limit) fails here until the validator follows.
import { readdirSync, readFileSync } from 'node:fs';
import { join, resolve } from 'node:path';

import {
  COMMAND_TYPES,
  toCommandMessage,
  toDriveMessage,
  type RobotCommand,
} from './robot-command';
import {
  COMMAND_REJECTION_REASONS,
  DRIVING_END_REASONS,
  DRIVING_STATES,
  InvalidRobotMessageError,
  MAX_ROBOTS_PER_HELLO,
  MAX_YAW_RAD,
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
  'driving.state.v1': 'driving_state',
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

  it('covers the four incoming messages on both sides', () => {
    for (const kind of ['valid', 'invalid'] as const) {
      expect(new Set(incomingFixtures(kind).map(([, event]) => event)).size).toBe(4);
    }
  });

  const missionId = '0193b0a0-0000-7000-8000-0000000000aa';
  const sessionId = '0193b0a0-0000-7000-8000-0000000000bb';
  const commands: [string, RobotCommand][] = [
    ['start-mission', { type: 'START_MISSION', missionId, target: { xM: 30, yM: 20 } }],
    ['cancel-mission', { type: 'CANCEL_MISSION', missionId }],
    ['emergency-stop', { type: 'EMERGENCY_STOP' }],
    ['reset-emergency-stop', { type: 'RESET_EMERGENCY_STOP' }],
    ['start-manual', { type: 'START_MANUAL', sessionId }],
    ['end-manual', { type: 'END_MANUAL', sessionId }],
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

  it.each([
    ['forward', { sequence: 12, linearMps: 0.8, angularRadps: -0.5 }],
    ['stand-still', { sequence: 1, linearMps: 0, angularRadps: 0 }],
  ])('writes the outgoing motion order exactly like drive.v1--%s', (name, order) => {
    const message = toDriveMessage({
      robotId: 'rbt-sim-amr-0001',
      sessionId,
      order,
      expiresAt: new Date('2026-12-28T10:00:00.500Z'),
    });

    expect(JSON.parse(message)).toEqual({
      event: 'drive',
      data: readJson('examples', 'robot-channel', 'valid', `drive.v1--${name}.json`),
    });
  });
});

describe('robot-message.ts mirrors the schemas (drift guard)', () => {
  const hello = schema('hello');
  const result = schema('command.result');
  const finished = schema('mission.finished');
  const command = schema('command');
  const drive = schema('drive');
  const driving = schema('driving.state');
  const common = readJson('schemas', 'common.v1.schema.json');
  const pose = at(common, '$defs', 'Pose2D');
  const velocity = at(common, '$defs', 'Twist2D');
  const robot = at(hello.properties, 'robots', 'items');
  const lastMission = at(robot, 'properties', 'last_mission', 'anyOf', 0);

  it('knows the same fields, all of them required', () => {
    const expected: [unknown, string[]][] = [
      [hello, ['robots']],
      [robot, ['robot_id', 'emergency_stopped', 'active_mission_id', 'last_mission']],
      [lastMission, ['mission_id', 'outcome', 'reason']],
      [result, ['command_id', 'robot_id', 'result', 'reason']],
      [finished, ['mission_id', 'robot_id', 'outcome', 'reason']],
      [
        driving,
        ['robot_id', 'session_id', 'state', 'end_reason', 'last_sequence', 'pose', 'velocity'],
      ],
      [pose, ['frame_id', 'x_m', 'y_m', 'yaw_rad']],
      [velocity, ['linear_x_mps', 'angular_z_radps']],
      // Outgoing: the robot closes the channel of all the robots when a field is missing.
      [drive, ['robot_id', 'session_id', 'sequence', 'expires_at', 'linear_mps', 'angular_radps']],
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

  it('has the same driving states, end reasons and limits', () => {
    expect(at(driving, 'properties', 'state', 'enum')).toEqual([...DRIVING_STATES]);
    expect(at(driving, 'properties', 'end_reason', 'anyOf', 0, 'enum')).toEqual([
      ...DRIVING_END_REASONS,
    ]);
    expect(at(driving, 'properties', 'last_sequence', 'minimum')).toBe(0);
    expect(at(pose, 'properties', 'frame_id', 'enum')).toEqual(['map']);
    expect(at(pose, 'properties', 'yaw_rad', 'maximum')).toBe(MAX_YAW_RAD);
    expect(at(pose, 'properties', 'yaw_rad', 'minimum')).toBe(-MAX_YAW_RAD);
  });

  it('has the same patterns and the same limit of robots', () => {
    expect(at(common, '$defs', 'RobotId', 'pattern')).toBe(ROBOT_ID_PATTERN.source);
    expect(at(common, '$defs', 'Uuid', 'pattern')).toBe(UUID_PATTERN.source);
    expect(at(hello.properties, 'robots', 'minItems')).toBe(1);
    expect(at(hello.properties, 'robots', 'maxItems')).toBe(MAX_ROBOTS_PER_HELLO);
  });
});
