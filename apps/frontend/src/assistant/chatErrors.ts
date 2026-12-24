import { ApiError, NetworkError } from '../api/http';
import { ContractError, type NeedsApproval } from '../api/types';

/**
 * The assistant's failures as readable sentences, for the JSON route, the stream route and the
 * decision route alike: one message per HTTP status or error type, never the server's raw text
 * except a 422's detail. Also which failures are worth a "Try again" button.
 */

/** The proposal a chat 409 carries: the user must decide on it before asking anything else. */
export function pendingProposalOf(error: unknown): NeedsApproval | null {
  if (error instanceof ApiError && error.status === 409) {
    return error.problem?.needs_approval ?? null;
  }
  return null;
}

export const DECIDE_FIRST =
  'A maintenance proposal is waiting for your decision. Approve or reject it, then ask again.';
export const APPROVE_FORBIDDEN =
  'Your account may not approve maintenance work orders. A maintenance engineer or an admin can; you can still reject the proposal.';
export const PROPOSAL_GONE =
  'This proposal is no longer waiting for a decision: it was already decided or has expired. Ask again if the work is still needed.';

/** A readable message for a failed decision. 401 never gets here: the session has ended. */
export function decisionErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 403) {
      return APPROVE_FORBIDDEN;
    }
    if (error.status === 404) {
      return PROPOSAL_GONE;
    }
    if (error.status === 409) {
      return DECIDE_FIRST;
    }
    if (error.status === 400 || error.status === 422) {
      return 'The assistant could not accept this decision. Reload the page and try again.';
    }
  }
  return chatErrorMessage(error);
}

export const TOO_MANY_QUESTIONS = 'Too many questions. Wait a moment, then ask again.';
/**
 * 503. The service answers 503 without a detail for every server-side cause (no AWS credentials
 * for Bedrock, the model down, the fleet backend down), so the page cannot tell them apart and names them all.
 */
export const ASSISTANT_UNAVAILABLE =
  'The assistant is unavailable: the model (AWS credentials or Bedrock) or the fleet backend is unavailable. The fleet view still works.';
/** No answer at all: network error, or the dev proxy's 502/504 when the service is not running. */
export const ASSISTANT_UNREACHABLE =
  'The assistant service cannot be reached. The fleet view still works; try again in a minute.';

/** A malformed answer or event (ContractError), including a stream event over the size cap. */
export const NOT_UNDERSTOOD = 'The assistant sent an answer this page does not understand.';

/** A 504 with problem details: the agent's own deadline, not an unreachable service. */
export const ASSISTANT_TIMED_OUT =
  'The assistant ran out of time before it could answer. Try again, or ask a shorter question.';

/** Failures where asking the same question again may work: the page offers "Try again". */
export function isRetryable(error: unknown): boolean {
  return (
    error instanceof NetworkError ||
    (error instanceof ApiError && [502, 503, 504].includes(error.status))
  );
}

/** A readable message for a failed chat call. 401 never gets here: the session has ended. */
export function chatErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 409 && error.problem?.needs_approval !== undefined) {
      return DECIDE_FIRST;
    }
    if (error.status === 429) {
      return TOO_MANY_QUESTIONS;
    }
    if (error.status === 400 || error.status === 422) {
      const detail = error.problem?.detail;
      return detail === undefined
        ? 'The assistant could not accept this question. Rephrase it and try again.'
        : `The assistant could not accept this question: ${detail}`;
    }
    if (error.status === 503) {
      return ASSISTANT_UNAVAILABLE;
    }
    if (error.status === 504) {
      // The agent's own deadline sends problem details; a proxy's 504 has no such body.
      return error.problem === null ? ASSISTANT_UNREACHABLE : ASSISTANT_TIMED_OUT;
    }
    if (error.status === 502) {
      return ASSISTANT_UNREACHABLE;
    }
    return `The assistant request failed (HTTP ${String(error.status)}).`;
  }
  if (error instanceof NetworkError) {
    return ASSISTANT_UNREACHABLE;
  }
  if (error instanceof ContractError) {
    return NOT_UNDERSTOOD;
  }
  return 'The assistant request failed.';
}
