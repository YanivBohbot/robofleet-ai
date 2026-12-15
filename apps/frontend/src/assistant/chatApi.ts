import { ApiError, NetworkError } from '../api/http';
import {
  ContractError,
  parseChatAnswer,
  type ChatAnswer,
  type ChatHistoryItem,
  type DecisionOutcome,
  type NeedsApproval,
} from '../api/types';

/**
 * Client of the AI assistant, the Strands fleet agent (services/fleet-agent, ADR-0017):
 * POST /assistant/v1/chat, same bearer token as the backend, proxied by Vite to 127.0.0.1:8100.
 */
export const CHAT_PATH = '/assistant/v1/chat';
/** A human's decision on a pending maintenance proposal (ADR-0020). */
export const APPROVE_PATH = '/assistant/v1/chat/approve';
export const MAX_MESSAGE_LENGTH = 1000;
/** The service accepts at most this many history items; older turns are dropped client-side. */
export const HISTORY_LIMIT = 10;
/** The service's limit per history item (its answers are capped at the same length). */
export const HISTORY_CONTENT_LIMIT = 4000;

export interface ChatTurn {
  id: number;
  role: 'user' | 'assistant';
  content: string;
  refused?: boolean;
  toolsUsed?: string[];
  /**
   * On the answer to a decision: the server's outcome, shown as a fixed status line above the
   * model's text. `null` when the server sent none. Never part of the history.
   */
  outcome?: DecisionOutcome | null;
}

export function toHistory(turns: readonly ChatTurn[]): ChatHistoryItem[] {
  return turns
    .slice(-HISTORY_LIMIT)
    .map(({ role, content }) => ({ role, content: content.slice(0, HISTORY_CONTENT_LIMIT) }));
}

type Request = (
  path: string,
  options: { method: 'POST'; body: unknown; signal?: AbortSignal },
) => Promise<unknown>;

export async function sendChat(
  request: Request,
  message: string,
  history: readonly ChatTurn[],
  signal?: AbortSignal,
): Promise<ChatAnswer> {
  const body = await request(CHAT_PATH, {
    method: 'POST',
    body: { message, history: toHistory(history) },
    ...(signal === undefined ? {} : { signal }),
  });
  return parseChatAnswer(body);
}

export type Decision = 'approve' | 'reject';

/** The roles the fleet agent lets approve (it asks the backend; this copy is only cosmetic). */
export const APPROVER_ROLES: readonly string[] = ['MAINTENANCE_ENGINEER', 'ADMIN'];

export function canApprove(role: string | undefined): boolean {
  return role !== undefined && APPROVER_ROLES.includes(role);
}

/**
 * POST /assistant/v1/chat/approve. The body is exactly `{interrupt_id, decision}`: the service
 * refuses any other field (422). The answer is a chat answer, which may carry a new proposal.
 */
export async function sendDecision(
  request: Request,
  proposal: NeedsApproval,
  decision: Decision,
): Promise<ChatAnswer> {
  const body = await request(APPROVE_PATH, {
    method: 'POST',
    body: { interrupt_id: proposal.interrupt_id, decision },
  });
  return parseChatAnswer(body);
}

/** The proposal a chat 409 carries: the user must decide on it before asking anything else. */
export function pendingProposalOf(error: unknown): NeedsApproval | null {
  if (error instanceof ApiError && error.status === 409) {
    return error.problem?.needs_approval ?? null;
  }
  return null;
}

export interface OutcomeLine {
  text: string;
  tone: 'ok' | 'warn' | 'neutral';
}

/** The fixed status line of a decision, from the server's facts only (never the model's text). */
export function outcomeLine(outcome: DecisionOutcome | null): OutcomeLine {
  if (outcome === null) {
    return {
      text: 'The server did not report what this decision did. Do not rely on the reply below.',
      tone: 'warn',
    };
  }
  if (outcome.decision === 'reject') {
    return { text: `Proposal for ${outcome.robot_id} rejected, nothing created.`, tone: 'neutral' };
  }
  return outcome.work_order_created
    ? { text: `Work order created for ${outcome.robot_id}.`, tone: 'ok' }
    : {
        text: `Approved, but the work order for ${outcome.robot_id} could not be saved. Nothing was created.`,
        tone: 'warn',
      };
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
 * 503. The service answers 503 without a detail for every server-side cause (no OpenAI key, model
 * provider down, fleet backend down), so the page cannot tell them apart and names them all.
 */
export const ASSISTANT_UNAVAILABLE =
  'The assistant is unavailable: no model API key is configured on the server, or the model or the fleet backend is down. The fleet view still works.';
/** No answer at all: network error, or the dev proxy's 502/504 when the service is not running. */
export const ASSISTANT_UNREACHABLE =
  'The assistant service cannot be reached. The fleet view still works; try again in a minute.';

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
    if (error.status === 502 || error.status === 504) {
      return ASSISTANT_UNREACHABLE;
    }
    return `The assistant request failed (HTTP ${String(error.status)}).`;
  }
  if (error instanceof NetworkError) {
    return ASSISTANT_UNREACHABLE;
  }
  if (error instanceof ContractError) {
    return 'The assistant sent an answer this page does not understand.';
  }
  return 'The assistant request failed.';
}
