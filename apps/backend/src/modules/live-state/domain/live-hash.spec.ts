import { validateLiveHash } from './live-hash';

/** A complete, valid hash as the telemetry worker writes it (contract fixture telemetry-applied). */
const FULL: Record<string, string> = {
  connectivity: 'ONLINE',
  operational_status: 'EXECUTING_MISSION',
  x_m: '12.4',
  y_m: '3.75',
  yaw_rad: '1.5708',
  battery_percentage: '76.5',
  charging: 'false',
  temperature_c: '41.2',
  mission_id: '0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d',
  mission_progress_percent: '42',
  last_seen_at: '2026-12-06T11:30:00.250Z',
  last_sequence: '1842',
  updated_at: '2026-12-06T11:30:00.262Z',
};

const MINIMAL: Record<string, string> = {
  last_seen_at: '2026-12-06T11:30:01Z',
  last_sequence: '1843',
  updated_at: '2026-12-06T11:30:01.009Z',
};

function problemsOf(raw: Record<string, unknown>): readonly string[] {
  const result = validateLiveHash(raw);
  return result.valid ? [] : result.problems;
}

describe('validateLiveHash (live.v1 read-model contract)', () => {
  it('accepts a complete hash and returns its known fields', () => {
    const result = validateLiveHash(FULL);

    expect(result).toEqual({ valid: true, hash: FULL });
  });

  it('accepts a hash with only the required fields', () => {
    expect(validateLiveHash(MINIMAL)).toEqual({ valid: true, hash: MINIMAL });
  });

  it('ignores unknown fields (tolerant reader) and does not return them', () => {
    const result = validateLiveHash({ ...MINIMAL, future_field: 'x' });

    expect(result).toEqual({ valid: true, hash: MINIMAL });
  });

  it.each(['last_sequence', 'last_seen_at', 'updated_at'])(
    'rejects a hash without the required field %s',
    (field) => {
      const raw = Object.fromEntries(Object.entries(MINIMAL).filter(([key]) => key !== field));

      expect(problemsOf(raw)).toEqual([`${field}: required`]);
    },
  );

  it.each([
    ['0', true],
    ['-3.5', true],
    ['-1.2e-05', true],
    ['1E+3', true],
    ['12.4', true],
    ['NaN', false],
    ['inf', false],
    ['Infinity', false],
    ['', false],
    [' 1', false],
    ['01', false],
    ['1.', false],
    ['.5', false],
    ['+1', false],
    ['0x10', false],
    // Matches the decimal pattern, but Number() gives Infinity: not a finite number.
    ['1e400', false],
    ['-1e400', false],
  ])('decimal field x_m = %j is valid: %s', (value, valid) => {
    expect(validateLiveHash({ ...MINIMAL, x_m: value }).valid).toBe(valid);
  });

  it('names the field and the rule, never the rejected value', () => {
    const problems = problemsOf({ ...MINIMAL, x_m: 'secret-looking-value', charging: 'yes' });

    expect(problems).toEqual(['x_m: pattern', 'charging: enum']);
    expect(JSON.stringify(problems)).not.toContain('secret-looking-value');
    expect(JSON.stringify(problems)).not.toContain('yes');
  });

  it('reports a non-finite decimal as `finite`', () => {
    expect(problemsOf({ ...MINIMAL, temperature_c: '1e400' })).toEqual(['temperature_c: finite']);
  });

  it.each([
    ['connectivity', 'BROKEN'],
    ['operational_status', 'flying'],
    ['charging', 'TRUE'],
  ])('rejects %s = %j (enum)', (field, value) => {
    expect(problemsOf({ ...MINIMAL, [field]: value })).toEqual([`${field}: enum`]);
  });

  it('rejects a mission_id that is not a UUID', () => {
    expect(problemsOf({ ...MINIMAL, mission_id: 'mission-1' })).toEqual(['mission_id: pattern']);
  });

  it.each(['-1', '01', '1.0', 'abc', ''])('rejects last_sequence = %j', (value) => {
    expect(problemsOf({ ...MINIMAL, last_sequence: value })).toEqual(['last_sequence: pattern']);
  });

  it.each([
    ['2026-12-06T11:30:01+01:00', 'pattern'],
    ['2026-12-06t11:30:01z', 'pattern'],
    ['2026-12-06T11:30:01.1234567Z', 'pattern'],
    ['2026-12-06 11:30:01Z', 'pattern'],
    ['2026-02-30T11:30:01Z', 'format'],
    ['2025-02-29T00:00:00Z', 'format'],
    ['2026-04-31T00:00:00Z', 'format'],
  ])('rejects the timestamp %j (%s)', (value, rule) => {
    expect(problemsOf({ ...MINIMAL, last_seen_at: value })).toEqual([`last_seen_at: ${rule}`]);
  });

  it('accepts 29 February of a leap year', () => {
    expect(validateLiveHash({ ...MINIMAL, updated_at: '2028-02-29T23:59:59.999999Z' }).valid).toBe(
      true,
    );
  });

  it('rejects a value that is not a string (Redis only stores strings)', () => {
    expect(problemsOf({ ...MINIMAL, x_m: 12.4 })).toEqual(['x_m: type']);
  });

  it('rejects something that is not an object', () => {
    expect(validateLiveHash(null).valid).toBe(false);
    expect(validateLiveHash(['a']).valid).toBe(false);
    expect(validateLiveHash('x').valid).toBe(false);
  });

  it('reports every problem of a hash, in field order', () => {
    expect(problemsOf({ x_m: 'a', yaw_rad: 'b' })).toEqual([
      'x_m: pattern',
      'yaw_rad: pattern',
      'last_seen_at: required',
      'last_sequence: required',
      'updated_at: required',
    ]);
  });
});
