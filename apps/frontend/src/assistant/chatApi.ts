import { ApiError, NetworkError } from '../api/http';
import {
  ContractError,
  parseChatAnswer,
  type ChatAnswer,
  type ChatHistoryItem,
} from '../api/types';

/**
 * Client of the AI assistant, the Strands fleet agent (services/fleet-agent, ADR-0017):
 * POST /assistant/v1/chat, same bearer token as the backend, proxied by Vite to 127.0.0.1:8100.
 */
export const CHAT_PATH = '/assistant/v1/chat';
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

export const TOO_MANY_QUESTIONS = 'Too many questions. Wait a moment, then ask again.';
export const ASSISTANT_UNAVAILABLE =
  'The assistant is unavailable right now. The fleet view still works; try again in a minute.';

/** A readable message for a failed chat call. 401 never gets here: the session has ended. */
export function chatErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 429) {
      return TOO_MANY_QUESTIONS;
    }
    if (error.status === 400 || error.status === 422) {
      const detail = error.problem?.detail;
      return detail === undefined
        ? 'The assistant could not accept this question. Rephrase it and try again.'
        : `The assistant could not accept this question: ${detail}`;
    }
    if (error.status === 502 || error.status === 503 || error.status === 504) {
      return ASSISTANT_UNAVAILABLE;
    }
    return `The assistant request failed (HTTP ${String(error.status)}).`;
  }
  if (error instanceof NetworkError) {
    return ASSISTANT_UNAVAILABLE;
  }
  if (error instanceof ContractError) {
    return 'The assistant sent an answer this page does not understand.';
  }
  return 'The assistant request failed.';
}
