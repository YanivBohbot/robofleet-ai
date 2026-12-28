/** What is really known after an emergency stop request, or after its reset. */
import { ApiError } from '../api/http';
import { ContractError, isRecord } from '../api/types';

export type SafetyCommand = 'stop' | 'reset';

export type SafetyOutcomeKind =
  /** No answer yet. */
  | 'sending'
  /** The robot itself confirmed. */
  | 'confirmed'
  /** The robot may or may not have received it. */
  | 'not_confirmed'
  /** The backend says that nothing reached the robot. */
  | 'not_sent'
  /** The backend or the robot said no. */
  | 'refused';

export interface SafetyOutcome {
  kind: SafetyOutcomeKind;
  /** The API's own explanation, when it gave one. */
  detail: string | null;
}

/** Throws unless the answer says that this robot accepted the command. */
export function checkConfirmation(body: unknown, robotId: string): void {
  if (!isRecord(body) || body.result !== 'ACCEPTED' || body.robot_id !== robotId) {
    throw new ContractError('emergency stop answer');
  }
}

/** In doubt the answer is "not confirmed": the operator must not believe that the robot stopped. */
export function outcomeOfError(error: unknown): SafetyOutcome {
  if (!(error instanceof ApiError)) {
    return { kind: 'not_confirmed', detail: null };
  }
  const detail = error.problem?.detail ?? null;
  // A proxy can also answer 503, but without the backend's explanation: that one proves nothing.
  if (error.status === 503 && detail !== null) {
    return { kind: 'not_sent', detail };
  }
  if ([400, 401, 403, 404, 409].includes(error.status)) {
    return { kind: 'refused', detail };
  }
  return { kind: 'not_confirmed', detail };
}

type FailedKind = Exclude<SafetyOutcomeKind, 'sending' | 'confirmed'>;

const STOP_HEADLINES: Record<FailedKind, string> = {
  not_confirmed: 'Not confirmed: it may still be moving',
  not_sent: 'Not connected: nothing was sent',
  refused: 'Refused: it may still be moving',
};

const RESET_HEADLINES: Record<FailedKind, string> = {
  not_confirmed: 'Not confirmed: it may start moving again',
  not_sent: 'Nothing was sent: the stop is not reset',
  refused: 'Refused: the stop is not reset',
};

export function safetyHeadline(command: SafetyCommand, kind: FailedKind): string {
  return command === 'stop' ? STOP_HEADLINES[kind] : RESET_HEADLINES[kind];
}
