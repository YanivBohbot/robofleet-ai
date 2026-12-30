import { describe, expect, it } from 'vitest';

import { ContractError, parseProblem } from './types';
import {
  deriveRobotId,
  parseRobot,
  registerFieldOf,
  robotPath,
  validateRegistration,
  type RegisterFormValues,
} from './robots';

const VALID: RegisterFormValues = {
  serial_number: 'TEST-UI-0001',
  model: 'sim-amr-v1',
  site_id: 'warehouse-1',
  capabilities: ['transport', 'navigate'],
  firmware_version: '',
  software_version: '',
};

describe('validateRegistration', () => {
  it('builds the request body: capabilities in contract order, empty versions omitted', () => {
    const result = validateRegistration(VALID);
    expect(result).toEqual({
      ok: true,
      body: {
        serial_number: 'TEST-UI-0001',
        model: 'sim-amr-v1',
        site_id: 'warehouse-1',
        capabilities: ['navigate', 'transport'],
      },
    });
    if (result.ok) {
      expect('firmware_version' in result.body).toBe(false);
    }
  });

  it('keeps versions when given and accepts no capability at all', () => {
    expect(
      validateRegistration({
        ...VALID,
        capabilities: [],
        firmware_version: '1.2.0',
        software_version: '2.0.0+build_7',
      }),
    ).toEqual({
      ok: true,
      body: {
        serial_number: 'TEST-UI-0001',
        model: 'sim-amr-v1',
        site_id: 'warehouse-1',
        capabilities: [],
        firmware_version: '1.2.0',
        software_version: '2.0.0+build_7',
      },
    });
  });

  it('rejects what the DTO rejects, one message per field', () => {
    const result = validateRegistration({
      serial_number: 'has space',
      model: '',
      site_id: 'x'.repeat(65),
      capabilities: ['navigate', 'navigate'],
      firmware_version: 'v 1',
      software_version: 'x'.repeat(33),
    });
    expect(result.ok).toBe(false);
    if (!result.ok) {
      expect(Object.keys(result.errors).sort()).toEqual([
        'capabilities',
        'firmware_version',
        'model',
        'serial_number',
        'site_id',
        'software_version',
      ]);
      expect(result.errors.model).toBe('Enter a model.');
    }
  });

  it('accepts the length limits exactly', () => {
    expect(
      validateRegistration({
        ...VALID,
        serial_number: 'A'.repeat(40),
        model: 'm'.repeat(64),
        site_id: 's'.repeat(64),
        firmware_version: '1'.repeat(32),
      }).ok,
    ).toBe(true);
    expect(validateRegistration({ ...VALID, serial_number: 'A'.repeat(41) }).ok).toBe(false);
    expect(validateRegistration({ ...VALID, serial_number: 'SIM_AMR' }).ok).toBe(false);
  });
});

describe('robot ids and paths', () => {
  it('derives the id like the backend and refuses ids that do not match the pattern', () => {
    expect(deriveRobotId('SIM-AMR-0003')).toBe('rbt-sim-amr-0003');
    expect(robotPath('rbt-sim-amr-0003', '/live')).toBe('/api/v1/robots/rbt-sim-amr-0003/live');
    expect(() => robotPath('../auth/login')).toThrow(ContractError);
    expect(() => robotPath('rbt-A')).toThrow(ContractError);
  });

  it('maps a problem field path to a form field', () => {
    expect(registerFieldOf('capabilities.0')).toBe('capabilities');
    expect(registerFieldOf('model')).toBe('model');
    expect(registerFieldOf('robot_id')).toBeNull();
    expect(registerFieldOf(undefined)).toBeNull();
  });
});

describe('parsers', () => {
  it('parses a robot and rejects an unknown capability', () => {
    const robot = {
      robot_id: 'rbt-sim-amr-0001',
      serial_number: 'SIM-AMR-0001',
      model: 'sim-amr-v1',
      site_id: 'warehouse-1',
      capabilities: ['navigate'],
      firmware_version: null,
      software_version: '1.0.0',
      lifecycle_state: 'ACTIVE',
      registered_at: '2026-12-09T10:00:00.000Z',
    };
    expect(parseRobot(robot)).toEqual(robot);
    expect(() => parseRobot({ ...robot, capabilities: ['fly'] })).toThrow(ContractError);
    expect(() => parseRobot({ ...robot, lifecycle_state: 'GONE' })).toThrow(ContractError);
  });

  it('keeps the well-formed problem errors only', () => {
    expect(
      parseProblem({
        title: 'Bad Request',
        status: 400,
        errors: [{ field: 'model', message: 'bad' }, { message: 'general' }, { field: 1 }, 'x'],
      }),
    ).toEqual({
      title: 'Bad Request',
      status: 400,
      errors: [{ field: 'model', message: 'bad' }, { message: 'general' }],
    });
  });
});
