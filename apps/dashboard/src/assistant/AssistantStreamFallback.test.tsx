import { screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { PROPOSAL, ask, body, calls, streamBackend } from '../test/assistantStream';
import { jsonBody, jsonResponse, problem } from '../test/fixtures';
import { renderLoggedIn } from '../test/renderApp';
import { CHAT_PATH } from './chatApi';
import { ASSISTANT_UNAVAILABLE, DECIDE_FIRST, TOO_MANY_QUESTIONS } from './chatErrors';
import { STREAM_FALLBACK_WARNING } from './chatStream';

/**
 * The stream route's answers that are not a stream: a failure before the stream opens and the
 * pre-check refusal are ordinary JSON answers, handled exactly like the JSON route's (and never
 * re-asked there). Only a 404 (an older agent) falls back to POST /assistant/v1/chat.
 */

describe('assistant stream route, JSON answers', () => {
  it('ends the session on a JSON 401 before the stream opens', async () => {
    await renderLoggedIn(streamBackend(() => problem(401, 'Unauthorized')));
    ask('Who am I?');
    await screen.findByText('Your session ended. Log in again to continue.');
  });

  it('asks the user to wait on a JSON 429 before the stream opens, with no retry button', async () => {
    const fetchMock = await renderLoggedIn(streamBackend(() => problem(429, 'Too Many Requests')));
    const panel = ask('Battery of robot 1?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(TOO_MANY_QUESTIONS);
    expect(within(panel).queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('names the server-side causes of a JSON 503 before the stream opens, never re-asking', async () => {
    const fetchMock = await renderLoggedIn(
      streamBackend(() => problem(503, 'Service Unavailable')),
    );
    const panel = ask('Anything wrong?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(ASSISTANT_UNAVAILABLE);
    within(panel).getByRole('button', { name: 'Try again' });
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('shows the pending proposal of a JSON 409 before the stream opens', async () => {
    const fetchMock = await renderLoggedIn(
      streamBackend(() =>
        jsonResponse(409, {
          type: 'about:blank',
          title: 'Conflict',
          status: 409,
          needs_approval: PROPOSAL,
        }),
      ),
    );
    const panel = ask('Which robot has the lowest battery?');
    await within(panel).findByRole('group', { name: 'Maintenance proposal' });
    expect((await within(panel).findByRole('alert')).textContent).toBe(DECIDE_FIRST);
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('shows the pre-check refusal, a JSON 200, as a refused answer', async () => {
    const fetchMock = await renderLoggedIn(
      streamBackend(() =>
        jsonResponse(
          200,
          body('I cannot move robots. I can only read fleet data.', { refused: true }),
        ),
      ),
    );
    const panel = ask('Move robot 1 to the dock');
    await within(panel).findByText('I cannot move robots. I can only read fleet data.');
    within(panel).getByText('Refused: the assistant cannot control robots');
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('falls back to the JSON route when the stream route is missing (404)', async () => {
    const fetchMock = await renderLoggedIn(
      streamBackend(() => jsonResponse(404, { detail: 'Not Found' })),
    );
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    const panel = ask('Which robots are moving?');
    await within(panel).findByText('json route');
    expect(warn).toHaveBeenCalledWith(STREAM_FALLBACK_WARNING);
    expect(calls(fetchMock, CHAT_PATH).map(([, init]) => jsonBody(init))).toEqual([
      { message: 'Which robots are moving?', history: [] },
    ]);
  });
});
