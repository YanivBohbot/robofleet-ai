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
