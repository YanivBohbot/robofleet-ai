import { describe, expect, it } from 'vitest';

import { ApiError, NetworkError } from '../api/http';
import { ContractError } from '../api/types';
import { checkConfirmation, outcomeOfError } from './safetyOutcome';

const ROBOT = 'rbt-sim-amr-0001';

describe('what is known after an emergency stop request', () => {
  it('is confirmed only by an ACCEPTED answer about this robot', () => {
    expect(() => {
      checkConfirmation({ command_id: 'c', robot_id: ROBOT, result: 'ACCEPTED' }, ROBOT);
    }).not.toThrow();
    for (const body of [
      null,
      {},
      { robot_id: ROBOT, result: 'REJECTED' },
      { robot_id: 'rbt-sim-amr-0002', result: 'ACCEPTED' },
    ]) {
      expect(() => {
        checkConfirmation(body, ROBOT);
      }).toThrow(ContractError);
    }
  });

  it('is "not sent" only when the backend itself says so (503 with its detail)', () => {
    const detail = 'Robot rbt-sim-amr-0001 is not connected: the command was not sent.';
    expect(outcomeOfError(new ApiError(503, { detail }))).toEqual({ kind: 'not_sent', detail });
    // A 503 from a proxy says nothing about the robot.
    expect(outcomeOfError(new ApiError(503, null)).kind).toBe('not_confirmed');
  });

  it('is "refused" for the answers that explain a refusal', () => {
    for (const status of [403, 404, 409]) {
      expect(outcomeOfError(new ApiError(status, { detail: 'Why.' }))).toEqual({
        kind: 'refused',
        detail: 'Why.',
      });
    }
  });

  it('is "not confirmed" for everything else', () => {
    for (const error of [
      new ApiError(504, { detail: 'It may still be moving.' }),
      new ApiError(500, null),
      new ApiError(502, null),
      new NetworkError(null),
      new ContractError('emergency stop answer'),
      new DOMException('The operation timed out.', 'TimeoutError'),
    ]) {
      expect(outcomeOfError(error).kind).toBe('not_confirmed');
    }
  });
});
