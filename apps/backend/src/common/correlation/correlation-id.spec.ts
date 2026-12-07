import { resolveCorrelationId } from './correlation-id';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

describe('resolveCorrelationId', () => {
  it.each(['abc', 'req-42', 'a.b_c-D', '0190a3b2-7c1d-7e4f-8a9b-0c1d2e3f4a5b', 'x'.repeat(64)])(
    'keeps a valid caller id: %s',
    (id) => {
      expect(resolveCorrelationId(id)).toBe(id);
    },
  );

  it.each([
    ['missing', undefined],
    ['empty', ''],
    ['too long', 'x'.repeat(65)],
    ['space', 'a b'],
    ['newline (log injection)', 'abc\n{"level":60}'],
    ['quote', 'a"b'],
    ['repeated header', ['a', 'b']],
  ])('generates a UUID when the header is %s', (_label, header) => {
    expect(resolveCorrelationId(header)).toMatch(UUID);
  });

  it('generates a different id for each request', () => {
    expect(resolveCorrelationId(undefined)).not.toBe(resolveCorrelationId(undefined));
  });
});
