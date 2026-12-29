import { randomUUID } from 'node:crypto';

import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import { TooManyRequestsError } from './errors';
import type { CommandRejectionReason, DrivingEndReason, DrivingReport } from './robot-message';

/** The robot's own reasons, and the backend's when it hears nothing more about the session. */
export type SessionEnd = DrivingEndReason | 'lost_by_robot';

/** Why a session ended, in the driver's words. */
export const SESSION_END_TEXT: Record<SessionEnd, string> = {
  released: 'you released control',
  emergency_stop: 'an emergency stop was requested',
  no_orders: 'no order arrived for 5 seconds',
  replaced: 'another driving session replaced this one',
  lost_by_robot: 'the robot no longer reports this session, for example after a cut or a restart',
};

/** The robot's reasons to refuse a start or an end, in the driver's words. */
const REFUSAL_TEXT: Partial<Record<CommandRejectionReason, string>> = {
  emergency_stop_active: 'it is emergency stopped',
  charging_or_returning: 'it is charging or going back to its charger',
  another_mission_active: 'it is on a mission: cancel the mission first',
  expired: 'the command arrived too late',
  unknown_robot: 'it does not know this robot',
};

export function refusalText(reason: CommandRejectionReason | null): string {
  // The other reasons make no sense for these two commands.
  return (
    (reason === null ? undefined : REFUSAL_TEXT[reason]) ?? 'it did not understand the command'
  );
}

/** One user who drives one robot by hand (ADR-0027). The times are the backend's clock, in ms. */
export interface DrivingSession {
  readonly sessionId: string;
  readonly robotId: string;
  readonly driver: AuthenticatedUser;
  /** Emergency stops of this robot before the session. One more ends it. */
  readonly stopCount: number;
  /** The last order sent to the robot, 0 before the first one. */
  lastSequence: number;
  lastOrderMs: number;
  lastReportMs: number;
  /** When the orders of the last second arrived, for the rate limit. */
  recentOrdersMs: number[];
  latestReport: DrivingReport | null;
  /** null while the session goes on. */
  end: SessionEnd | null;
}

export function newSession(
  robotId: string,
  driver: AuthenticatedUser,
  stopCount: number,
  nowMs: number,
): DrivingSession {
  return {
    sessionId: randomUUID(),
    robotId,
    driver,
    stopCount,
    lastSequence: 0,
    lastOrderMs: nowMs,
    lastReportMs: nowMs,
    recentOrdersMs: [],
    latestReport: null,
    end: null,
  };
}

/** The times of the last `windowMs`, plus now. Throws when there are already `max` of them. */
export function addRecent(
  timesMs: readonly number[],
  nowMs: number,
  windowMs: number,
  max: number,
): number[] {
  const recentMs = timesMs.filter((timeMs) => nowMs - timeMs < windowMs);
  if (recentMs.length >= max) {
    throw new TooManyRequestsError(
      `At most ${String(max)} of these requests in ${String(windowMs / 1_000)} s: nothing was sent.`,
    );
  }
  return [...recentMs, nowMs];
}

/** An ADMIN may take over from an operator, and anyone may replace their own session. */
export function mayReplace(user: AuthenticatedUser, driver: AuthenticatedUser): boolean {
  return user.id === driver.id || (user.role === 'ADMIN' && driver.role === 'FLEET_OPERATOR');
}
