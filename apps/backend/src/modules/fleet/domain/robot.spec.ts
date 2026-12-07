import {
  MODEL_PATTERN,
  ROBOT_ID_PATTERN,
  SERIAL_NUMBER_PATTERN,
  SITE_ID_PATTERN,
  VERSION_PATTERN,
  deriveRobotId,
  differingAttributes,
  type Robot,
  type RobotRegistration,
} from './robot';

const REGISTRATION: RobotRegistration = {
  serialNumber: 'SIM-AMR-0001',
  model: 'sim-amr-v1',
  siteId: 'warehouse-1',
  capabilities: ['navigate', 'transport'],
  firmwareVersion: null,
  softwareVersion: '1.2.0',
};

const STORED: Robot = {
  ...REGISTRATION,
  robotId: 'rbt-sim-amr-0001',
  lifecycleState: 'ACTIVE',
  registeredAt: new Date('2026-12-07T10:00:00.000Z'),
};

describe('deriveRobotId', () => {
  it('prefixes rbt- to the lowercase serial (the simulator scenario ids)', () => {
    expect(deriveRobotId('SIM-AMR-0001')).toBe('rbt-sim-amr-0001');
    expect(deriveRobotId('SIM-AMR-0005')).toBe('rbt-sim-amr-0005');
  });

  it('derives the same id for serials that differ only by case', () => {
    expect(deriveRobotId('sim-amr-0001')).toBe(deriveRobotId('SIM-AMR-0001'));
  });

  it('produces an id matching the openapi RobotId pattern for every valid serial', () => {
    for (const serial of ['A', '0', 'x-Y-9', 'Z'.repeat(40)]) {
      expect(SERIAL_NUMBER_PATTERN.test(serial)).toBe(true);
      expect(deriveRobotId(serial)).toMatch(ROBOT_ID_PATTERN);
    }
  });
});

describe('serial and robot id patterns', () => {
  it.each(['', 'SIM_AMR_1', 'SIM AMR', 'É-1', 'A'.repeat(41), 'SIM-AMR-1\n'])(
    'rejects the serial %j',
    (serial) => {
      expect(SERIAL_NUMBER_PATTERN.test(serial)).toBe(false);
    },
  );

  it.each(['rbt-', 'RBT-sim', 'rbt-SIM', 'rbt-a_b', `rbt-${'a'.repeat(41)}`, 'robot-1'])(
    'rejects the robot id %j',
    (robotId) => {
      expect(ROBOT_ID_PATTERN.test(robotId)).toBe(false);
    },
  );
});

describe('text attribute patterns (model, site_id, versions)', () => {
  it('accept the simulator scenario values and usual version strings', () => {
    expect(MODEL_PATTERN.test('sim-amr-v1')).toBe(true);
    expect(SITE_ID_PATTERN.test('warehouse-1')).toBe(true);
    expect(SITE_ID_PATTERN.test('eu-west:site_2.b')).toBe(true);
    for (const version of ['1.2.0', '2.0.0-rc.1+build_7', 'v1']) {
      expect(VERSION_PATTERN.test(version)).toBe(true);
    }
  });

  // Control characters, NUL, lone surrogates and spaces must never reach the database or the logs.
  const hostile = ['', 'a\u0000b', '\u0000', 'a\nb', 'a b', '\ud800', 'é', 'a/b', 'a;b'];

  it.each(hostile)('model and site_id reject %j', (value) => {
    expect(MODEL_PATTERN.test(value)).toBe(false);
    expect(SITE_ID_PATTERN.test(value)).toBe(false);
  });

  it('model and site_id are limited to 64 characters', () => {
    expect(MODEL_PATTERN.test('m'.repeat(64))).toBe(true);
    expect(MODEL_PATTERN.test('m'.repeat(65))).toBe(false);
    expect(SITE_ID_PATTERN.test('s'.repeat(65))).toBe(false);
  });

  it.each([...hostile, 'v:1', 'v'.repeat(33)])('versions reject %j', (value) => {
    expect(VERSION_PATTERN.test(value)).toBe(false);
  });
});

describe('differingAttributes', () => {
  it('is empty for identical attributes', () => {
    expect(differingAttributes(STORED, REGISTRATION)).toEqual([]);
  });

  it('compares capabilities as a set (order does not matter)', () => {
    expect(
      differingAttributes(STORED, { ...REGISTRATION, capabilities: ['transport', 'navigate'] }),
    ).toEqual([]);
  });

  it('reports a capability added or removed', () => {
    expect(differingAttributes(STORED, { ...REGISTRATION, capabilities: ['navigate'] })).toEqual([
      'capabilities',
    ]);
    expect(
      differingAttributes(STORED, {
        ...REGISTRATION,
        capabilities: ['navigate', 'transport', 'inspect'],
      }),
    ).toEqual(['capabilities']);
  });

  it('compares the serial number case-sensitively', () => {
    expect(differingAttributes(STORED, { ...REGISTRATION, serialNumber: 'sim-amr-0001' })).toEqual([
      'serial_number',
    ]);
  });

  it('treats an omitted version as equal only to a stored null', () => {
    // firmware: stored null, omitted (null) → equal. software: stored "1.2.0", omitted → differs.
    expect(differingAttributes(STORED, { ...REGISTRATION, softwareVersion: null })).toEqual([
      'software_version',
    ]);
    expect(differingAttributes(STORED, { ...REGISTRATION, firmwareVersion: '0.9' })).toEqual([
      'firmware_version',
    ]);
  });

  it('names every differing field, in contract order and snake_case', () => {
    expect(
      differingAttributes(STORED, {
        ...REGISTRATION,
        model: 'sim-amr-v2',
        siteId: 'warehouse-2',
        softwareVersion: '1.3.0',
      }),
    ).toEqual(['model', 'site_id', 'software_version']);
  });
});
