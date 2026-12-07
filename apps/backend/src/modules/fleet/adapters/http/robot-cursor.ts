import { ROBOT_ID_PATTERN } from '../../domain/robot';

/**
 * `cursor` of GET /robots: the base64url of the last robot_id of the previous page (keyset
 * pagination on robot_id). Opaque to clients, so the format can change (e.g. to a composite key)
 * without a contract change. A transport detail, so it lives in the HTTP adapter.
 */

const BASE64URL = /^[A-Za-z0-9_-]+$/;
/** base64url length of the longest robot_id (44 bytes). */
const MAX_CURSOR_LENGTH = 60;

export class InvalidCursorError extends Error {
  constructor() {
    super('cursor is not a value returned as next_cursor by this endpoint.');
    this.name = 'InvalidCursorError';
  }
}

export function encodeRobotCursor(robotId: string): string {
  return Buffer.from(robotId, 'utf8').toString('base64url');
}

/**
 * The robot_id inside `cursor`. Rejects anything this endpoint could not have issued: Node's
 * decoder is lenient (it skips invalid characters), so the input must be canonical base64url
 * (re-encoding gives it back) and decode to a valid robot_id.
 */
export function decodeRobotCursor(cursor: string): string {
  if (cursor.length > MAX_CURSOR_LENGTH || !BASE64URL.test(cursor)) {
    throw new InvalidCursorError();
  }
  const robotId = Buffer.from(cursor, 'base64url').toString('utf8');
  if (!ROBOT_ID_PATTERN.test(robotId) || encodeRobotCursor(robotId) !== cursor) {
    throw new InvalidCursorError();
  }
  return robotId;
}
