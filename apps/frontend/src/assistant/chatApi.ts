import {
  parseChatAnswer,
  type ChatAnswer,
  type ChatHistoryItem,
  type DecisionOutcome,
  type NeedsApproval,
} from '../api/types';

/**
 * Client of the AI assistant, the Strands fleet agent (services/fleet-agent, ADR-0017):
 * POST /assistant/v1/chat, same bearer token as the backend, proxied by Vite to 127.0.0.1:8100.
 * The panel asks through the stream route first (`chatStream.ts`); this JSON call is its fallback.
 * Here: the paths, the history rules, the JSON calls and the decision outcome line. The readable
 * error messages of both routes are in `chatErrors.ts`.
 */
export const CHAT_PATH = '/assistant/v1/chat';
/** The same question with live progress (Server-Sent Events, `chatStream.ts`). */
export const CHAT_STREAM_PATH = '/assistant/v1/chat/stream';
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

/** The body of a question, identical by construction on the JSON and the stream route. */
export function chatBody(message: string, history: readonly ChatTurn[]) {
  return { message, history: toHistory(history) };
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
    body: chatBody(message, history),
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
