import { describe, expect, it } from 'vitest';

import { ApiError, NetworkError } from '../api/http';
import { FAILURE_REASONS } from '../api/missions';
import { failureText, missionProblem } from './missionText';

describe('mission texts', () => {
  it('explains every failure reason of the API in plain words', () => {
    for (const reason of FAILURE_REASONS) {
      expect(failureText(reason)).toMatch(/^[A-Z].*\.$/);
      expect(failureText(reason)).not.toContain('_');
    }
    expect(failureText('wheel_blocked')).toBe('Unknown reason (wheel_blocked).');
    expect(failureText(null)).toBe('The robot gave no reason.');
  });

  it('shows what the API said when it refused', () => {
    const refused = new ApiError(409, { detail: 'Robot rbt-sim-amr-0001 is not online.' });
    expect(missionProblem('send', 'Robot 1', refused)).toEqual({
      headline: 'Robot 1 was not sent',
      detail: 'Robot rbt-sim-amr-0001 is not online.',
    });
    expect(missionProblem('cancel', 'Robot 1', refused).headline).toBe(
      'The mission of Robot 1 was not cancelled',
    );
  });

  it('says "not confirmed" when the result is unknown: the robot may have got the order', () => {
    for (const error of [new NetworkError(null), new ApiError(502, null), new Error('timeout')]) {
      const send = missionProblem('send', 'Robot 1', error);
      expect(send.headline).toBe('Not confirmed: Robot 1 may have received the mission');
      expect(send.detail).toContain('Check the last missions');
      const cancel = missionProblem('cancel', 'Robot 1', error);
      expect(cancel.headline).toBe('Not confirmed: Robot 1 may still be on its mission');
    }
    const late = new ApiError(504, { detail: 'It may still be on its way.' });
    expect(missionProblem('cancel', 'Robot 1', late)).toEqual({
      headline: 'Not confirmed: Robot 1 may still be on its mission',
      detail: 'It may still be on its way.',
    });
  });
});
