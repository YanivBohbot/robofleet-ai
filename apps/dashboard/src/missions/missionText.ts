/** What the operator reads about a mission. */
import { ApiError } from '../api/http';
import type { FailureReason, MissionState } from '../api/missions';
import type { Tone } from '../fleet/format';

export const MISSION_STATE_TEXT: Record<MissionState, { label: string; tone: Tone }> = {
  ASSIGNED: { label: 'Not confirmed yet', tone: 'warn' },
  IN_PROGRESS: { label: 'On its way', tone: 'active' },
  COMPLETED: { label: 'Arrived', tone: 'ok' },
  FAILED: { label: 'Failed', tone: 'critical' },
  CANCELLED: { label: 'Cancelled', tone: 'neutral' },
};

const FAILURE_TEXT: Record<FailureReason, string> = {
  outside_warehouse: 'The point is outside the warehouse.',
  emergency_stop_active: 'The robot was in emergency stop.',
  low_battery: 'The battery is too low.',
  charging_or_returning: 'The robot was charging or going back to its dock.',
  another_mission_active: 'The robot was already on another mission.',
  expired: 'The order reached the robot too late.',
  invalid_command: 'The robot could not read the order.',
  unknown_robot: 'The robot is not known.',
  emergency_stop: 'Stopped by an emergency stop.',
  not_connected: 'The order was never sent to the robot.',
  lost_by_robot: 'The robot no longer had this mission, for example after a restart.',
  manual_control_active: 'Someone was driving the robot by hand.',
};

export function failureText(reason: string | null): string {
  if (reason === null) {
    return 'The robot gave no reason.';
  }
  return Object.hasOwn(FAILURE_TEXT, reason)
    ? FAILURE_TEXT[reason as FailureReason]
    : `Unknown reason (${reason}).`;
}

export interface MissionProblem {
  headline: string;
  detail: string;
}

/** The answers with which the backend says for sure that it did not do what was asked. */
const REFUSAL_STATUSES = [400, 403, 404, 409, 503];

/** `robot` is the robot's name. The API's `detail` is safe to show (plain text). */
export function missionProblem(
  action: 'send' | 'cancel',
  robot: string,
  error: unknown,
): MissionProblem {
  const detail = error instanceof ApiError ? error.problem?.detail : undefined;
  const isRefused =
    error instanceof ApiError && REFUSAL_STATUSES.includes(error.status) && detail !== undefined;
  if (action === 'send') {
    return {
      headline: isRefused
        ? `${robot} was not sent`
        : `Not confirmed: ${robot} may have received the mission`,
      detail: detail ?? 'No clear answer. Check the last missions before you send it again.',
    };
  }
  return {
    headline: isRefused
      ? `The mission of ${robot} was not cancelled`
      : `Not confirmed: ${robot} may still be on its mission`,
    detail: detail ?? 'No clear answer. Check its status, then cancel again if needed.',
  };
}
