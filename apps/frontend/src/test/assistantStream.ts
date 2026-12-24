import { fireEvent, screen, within } from '@testing-library/react';

import { CHAT_PATH, CHAT_STREAM_PATH } from '../assistant/chatApi';
import type { NeedsApproval } from '../api/types';
import { jsonResponse, sseResponse } from './fixtures';
import { backend, type renderLoggedIn } from './renderApp';

/**
 * Helpers of the assistant stream tests (`assistant/AssistantStream*.test.tsx`): a backend that
 * serves POST /assistant/v1/chat/stream, while the JSON route answers "json route" so a test can
 * tell when the page fell back to it. Mocked API only.
 */

export const CORRELATION_ID = '0b7c6f0e-4a1e-4c4f-9d55-6f0f3f7f9a10';

export const PROPOSAL: NeedsApproval = {
  interrupt_id: 'v1:tool_call:tooluse_abc123:6f0f3f7f-9a10-4c4f-9d55-0b7c6f0e4a1e',
  robot_id: 'rbt-sim-amr-0005',
  summary: 'Inspect the drive motor: temperature above 70 °C three times today.',
  priority: 'high',
};

/** A chat answer body (the JSON route's 200, or a `final` event's data). */
export function body(answer: string, extra: Record<string, unknown> = {}) {
  return { answer, refused: false, tools_used: [], correlation_id: CORRELATION_ID, ...extra };
}

/** A `final` event's data for an error after the stream opened. */
export function streamProblem(status: number, title: string, extra: Record<string, unknown> = {}) {
  return { status: 'error', problem: { type: 'about:blank', title, status, ...extra } };
}

export function streamBackend(reply: () => Response) {
  return backend((url) => {
    if (url === CHAT_STREAM_PATH) {
      return reply();
    }
    if (url === CHAT_PATH) {
      return jsonResponse(200, body('json route'));
    }
    return undefined;
  });
}

/** A stream route whose events the test sends by hand, one stream per question. */
export function manualStreams() {
  const streams: ReturnType<typeof sseResponse>[] = [];
  const handler = streamBackend(() => {
    const stream = sseResponse();
    streams.push(stream);
    return stream.response;
  });
  return { handler, streams, last: () => streams[streams.length - 1] };
}

/** A stream route that sends these events at once (then stays open unless `close`). */
export function cannedStream(events: string[], close = false) {
  return () => {
    const stream = sseResponse();
    events.forEach((event) => {
      stream.send(event);
    });
    if (close) {
      stream.close();
    }
    return stream.response;
  };
}

export function ask(question: string) {
  const panel = screen.getByRole('region', { name: 'Assistant' });
  fireEvent.change(within(panel).getByLabelText('Your question'), {
    target: { value: question },
  });
  fireEvent.click(within(panel).getByRole('button', { name: 'Ask' }));
  return panel;
}

export function calls(fetchMock: Awaited<ReturnType<typeof renderLoggedIn>>, path: string) {
  return fetchMock.mock.calls.filter(([url]) => url === path);
}
