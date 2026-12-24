/**
 * The assistant's question with live progress: POST /assistant/v1/chat/stream (services/fleet-agent
 * README, "Live progress (streaming)"). Same body and bearer token as POST /assistant/v1/chat, and
 * it resolves with the same ChatAnswer or throws the same errors, so the panel has one code path:
 * - a failure before the stream opens (401, 409, 429, 503...) and the pre-check refusal (a 200)
 *   are ordinary JSON answers: only a `text/event-stream` answer is read as a stream;
 * - `tool` events go to `onProgress`; `: ping` comments and unknown events are ignored;
 * - the single `final` event carries the JSON route's 200 body, or `{status: "error", problem}`,
 *   thrown as the ApiError the JSON route would give (its status is `problem.status`: there is no
 *   WWW-Authenticate header mid-stream), so a 401 inside it ends the session like any 401;
 * - a stream that ends without `final` is a NetworkError; an abort rethrows the signal's reason;
 * - a 404 means an older agent (or a misrouted gateway) without the stream route: the JSON route
 *   answers instead, with a console warning. Never on any other failure, since the agent would
 *   then run the same question twice.
 */
import { useCallback } from 'react';

import {
  ApiError,
  NetworkError,
  isAbort,
  readJsonResponse,
  requestJson,
  sendRequest,
} from '../api/http';
import {
  ContractError,
  isRecord,
  parseChatAnswer,
  parseProblem,
  type ChatAnswer,
} from '../api/types';
import { useSessionGuard } from '../auth/AuthContext';
import { CHAT_STREAM_PATH, chatBody, sendChat, type ChatTurn } from './chatApi';
import { SseParser } from './sse';
import { parseToolEvent, type ToolEvent } from './toolProgress';

export interface StreamOptions {
  signal: AbortSignal;
  onProgress: (event: ToolEvent) => void;
}

export const STREAM_FALLBACK_WARNING =
  'Assistant live progress is off: the stream route answered 404, so questions use the JSON route.';

/** The 404 fallback warns once per page load (a reload also ends the in-memory session). */
let fallbackWarned = false;

function parseFinal(data: string): ChatAnswer {
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    throw new ContractError('final event');
  }
  if (isRecord(value) && value.status === 'error') {
    const problem = parseProblem(value.problem);
    if (problem?.status === undefined) {
      throw new ContractError('final event problem');
    }
    throw new ApiError(problem.status, problem);
  }
  return parseChatAnswer(value);
}

async function readStream(
  body: ReadableStream<Uint8Array>,
  options: StreamOptions,
): Promise<ChatAnswer> {
  const { signal, onProgress } = options;
  const reader = body.getReader();
  const parser = new SseParser();
  const cancel = () => {
    reader.cancel().catch(() => undefined);
  };
  signal.addEventListener('abort', cancel, { once: true });
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) {
        break;
      }
      for (const event of parser.push(value)) {
        if (event.event === 'final') {
          return parseFinal(event.data);
        }
        const tool = event.event === 'tool' ? parseToolEvent(event.data) : null;
        if (tool !== null) {
          onProgress(tool);
        }
      }
    }
  } catch (error) {
    signal.throwIfAborted();
    if (isAbort(error) || error instanceof ApiError || error instanceof ContractError) {
      throw error;
    }
    throw new NetworkError(error);
  } finally {
    signal.removeEventListener('abort', cancel);
    parser.end();
    cancel();
  }
  signal.throwIfAborted();
  throw new NetworkError(new Error('The stream ended before its final event.'));
}

/** One streamed question. Resolves with null when the route does not exist (HTTP 404). */
export async function streamChat(
  token: string | null,
  message: string,
  history: readonly ChatTurn[],
  options: StreamOptions,
): Promise<ChatAnswer | null> {
  const response = await sendRequest(CHAT_STREAM_PATH, {
    method: 'POST',
    body: chatBody(message, history),
    token,
    signal: options.signal,
    accept: 'text/event-stream, application/json',
  });
  if (response.status === 404) {
    await response.body?.cancel();
    return null;
  }
  const type = response.headers.get('content-type')?.toLowerCase() ?? '';
  if (!response.ok || !type.startsWith('text/event-stream') || response.body === null) {
    return parseChatAnswer((await readJsonResponse(response)).body);
  }
  return readStream(response.body, options);
}

export type StreamingChat = (
  message: string,
  history: readonly ChatTurn[],
  options: StreamOptions,
) => Promise<ChatAnswer>;

/**
 * `streamChat` bound to the current session, with the JSON route as the 404 fallback. Both run
 * inside one session guard, so any 401 (before, inside or instead of the stream) ends the
 * session once, before the error reaches the caller.
 */
export function useStreamingChat(): StreamingChat {
  const guard = useSessionGuard();
  return useCallback(
    (message, history, options) =>
      guard(async (token) => {
        const answer = await streamChat(token, message, history, options);
        if (answer !== null) {
          return answer;
        }
        if (!fallbackWarned) {
          fallbackWarned = true;
          console.warn(STREAM_FALLBACK_WARNING);
        }
        const request = (path: string, init: Parameters<typeof requestJson>[1]) =>
          requestJson(path, { ...init, token });
        return sendChat(request, message, history, options.signal);
      }),
    [guard],
  );
}
