import { InvalidCursorError, decodeRobotCursor, encodeRobotCursor } from './robot-cursor';

describe('robot list cursor', () => {
  it('round-trips a robot_id through an opaque base64url string', () => {
    const cursor = encodeRobotCursor('rbt-sim-amr-0002');

    expect(cursor).toMatch(/^[A-Za-z0-9_-]+$/);
    expect(cursor).not.toContain('rbt-');
    expect(decodeRobotCursor(cursor)).toBe('rbt-sim-amr-0002');
  });

  it.each([
    ['an empty string', ''],
    ['characters outside base64url', 'cmJ0LXNpbS1hbXItMDAwMg=='],
    ['base64url of something that is not a robot_id', Buffer.from('robot-1').toString('base64url')],
    ['base64url of a robot_id plus garbage', Buffer.from('rbt-a\u0000x').toString('base64url')],
    ['a non-canonical encoding (trailing bits)', `${encodeRobotCursor('rbt-a')}B`],
    ['an over-long value', 'A'.repeat(200)],
  ])('rejects %s', (_case, cursor) => {
    expect(() => decodeRobotCursor(cursor)).toThrow(InvalidCursorError);
  });
});
