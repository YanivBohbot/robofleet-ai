/** What the operator reads while driving a robot, and after. `robot` is the robot's name. */
import { ApiError } from '../api/http';
import { ContractError } from '../api/types';
import type { RobotStatus } from './robotStatus';

export const ROBOT_STATUS_TEXT: Record<RobotStatus, string> = {
  waiting: 'Waiting for its first report',
  driving: 'Driving',
  still: 'Standing still',
  halted: 'Stopped by itself: no orders',
  no_report: 'The robot reports nothing',
  unconfirmed: 'No order confirmed',
};

/**
 * Why the page no longer drives, and what the operator can do. It stays on screen for as long as
 * nobody touches the panel, so it tells what happened, never what the robot does now.
 */
export interface EndText {
  headline: string;
  lines: readonly string[];
}

/** The API's `detail` is untrusted, but safe as plain text. */
function explain(error: unknown): string {
  if (error instanceof ApiError) {
    return error.problem?.detail ?? `The request failed (HTTP ${String(error.status)}).`;
  }
  return error instanceof ContractError ? 'The answer could not be read.' : 'There was no answer.';
}

/** The API says itself what happened. Then the page must not guess what the robot did. */
function hasDetail(error: unknown): boolean {
  return error instanceof ApiError && error.problem?.detail !== undefined;
}

const STOPS_BY_ITSELF = 'Without orders, a driven robot stops by itself and waits.';

function whatNow(robot: string): string {
  return `Check what ${robot} does, then take control again or send it on a mission.`;
}

export function notTakenText(robot: string, error: unknown): EndText {
  return {
    headline: `You did not get control of ${robot}`,
    lines: hasDetail(error)
      ? [explain(error)]
      : [
          explain(error),
          `If ${robot} received the request, it stopped and waited for orders.`,
          whatNow(robot),
        ],
  };
}

export function sessionOverText(robot: string, error: unknown): EndText {
  return {
    headline: `Your driving of ${robot} ended`,
    lines: hasDetail(error)
      ? [explain(error), whatNow(robot)]
      : [explain(error), STOPS_BY_ITSELF, whatNow(robot)],
  };
}

/** `detail` is the last explanation of the API, if it gave one. */
export function unconfirmedText(robot: string, detail: string | null): EndText {
  return {
    headline: `Your driving of ${robot} ended`,
    lines: [
      'No order was confirmed for 5 seconds.',
      detail === null ? STOPS_BY_ITSELF : `Last answer: ${detail}`,
      whatNow(robot),
    ],
  };
}

export function emergencyStopText(robot: string): EndText {
  return {
    headline: `Your driving of ${robot} ended`,
    lines: ['You pressed the emergency stop. Look next to its button for the result.'],
  };
}

/** The stop was pressed while the robot had not confirmed the control yet. */
export function stoppedBeforeControlText(robot: string): EndText {
  return {
    headline: `You did not get control of ${robot}`,
    lines: ['You pressed the emergency stop first. Look next to its button for the result.'],
  };
}

export function releasedText(robot: string): EndText {
  return {
    headline: `You released ${robot}`,
    lines: [
      'It was told to go back to its patrol, or to its dock if its battery was low.',
      // The API also answers 200 when the robot had already ended the session: then it waits.
      'If its session had already ended, it stayed where it was: take control again or send it on a mission.',
    ],
  };
}

export function notReleasedText(robot: string, error: unknown): EndText {
  return {
    headline: `The release of ${robot} was not confirmed`,
    lines: hasDetail(error)
      ? [explain(error)]
      : [explain(error), `${robot} may have gone back to its patrol, or stayed where it was.`],
  };
}
