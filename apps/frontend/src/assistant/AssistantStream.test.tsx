import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import {
  PROPOSAL,
  ask,
  body,
  calls,
  cannedStream,
  manualStreams,
  streamBackend,
  streamProblem,
} from '../test/assistantStream';
import { jsonBody, sseEvent, sseResponse } from '../test/fixtures';
import { renderLoggedIn } from '../test/renderApp';
import { CHAT_PATH, CHAT_STREAM_PATH } from './chatApi';
import {
  ASSISTANT_TIMED_OUT,
  ASSISTANT_UNAVAILABLE,
  ASSISTANT_UNREACHABLE,
  DECIDE_FIRST,
  NOT_UNDERSTOOD,
} from './chatErrors';
import { MAX_EVENT_CHARS } from './sse';

/**
 * Live progress, once the stream is open: the panel asks through POST /assistant/v1/chat/stream
 * (Server-Sent Events) and shows one progress line from its tool events, then the `final` event's
 * answer or error. Failures before the stream opens: `AssistantStreamFallback.test.tsx`.
 */

describe('assistant live progress (stream route)', () => {
  it('shows a progress line per tool, then replaces it with the final answer', async () => {
    const { handler, streams } = manualStreams();
    const fetchMock = await renderLoggedIn(handler);
    const panel = ask('Which robot has the lowest battery?');
    await waitFor(() => {
      expect(streams).toHaveLength(1);
    });
    const stream = streams[0];
    await within(panel).findByText('Reading the fleet data…');
    const status = within(panel).getByRole('status');
    expect(status.getAttribute('aria-live')).toBe('polite');
    expect(status.textContent).toBe('');

    stream?.send(
      sseEvent('tool', { id: 'tool-1', name: 'get_fleet_live_state', status: 'started' }),
    );
    await waitFor(() => {
      expect(status.textContent).toBe('Checking the fleet…');
    });
    expect(panel.querySelector('.chat__thinking')?.textContent).toBe('Checking the fleet…');

    stream?.send(': ping\n\n');
    stream?.send('event: thinking\ndata: {"text":"secret model text"}\n\n');
    stream?.send(
      sseEvent('tool', { id: 'tool-1', name: 'get_fleet_live_state', status: 'succeeded' }),
    );
    stream?.send(sseEvent('tool', { id: 'tool-2', name: 'mongo_find', status: 'started' }));
    await waitFor(() => {
      expect(status.textContent).toBe('Searching maintenance notes…');
    });
    expect(within(panel).queryByText(/secret model text/)).toBeNull();

    stream?.send(
      sseEvent(
        'final',
        body('rbt-sim-amr-0002 has the lowest battery (12 %).', {
          tools_used: ['get_fleet_live_state'],
        }),
      ),
    );
    await within(panel).findByText('rbt-sim-amr-0002 has the lowest battery (12 %).');
    expect(status.isConnected).toBe(false);
    expect(within(panel).queryByRole('status')).toBeNull();
    expect(within(panel).queryByText('Searching maintenance notes…')).toBeNull();
    expect(panel.querySelector('.chat__turn--pending')).toBeNull();

    const call = calls(fetchMock, CHAT_STREAM_PATH)[0];
    const headers = call?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.Authorization).toBe('Bearer test-token');
    expect(headers?.Accept).toContain('text/event-stream');
    expect(jsonBody(call?.[1])).toEqual({
      message: 'Which robot has the lowest battery?',
      history: [],
    });
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('shows a generic line for an unknown tool and never its raw name or id', async () => {
    const { handler, last } = manualStreams();
    await renderLoggedIn(handler);
    const panel = ask('Anything new?');
    await waitFor(() => {
      expect(last()).toBeDefined();
    });
    last()?.send(
      sseEvent('tool', { id: 'tool-7', name: '<b>raw_tool_name</b>', status: 'started' }),
    );
    const status = within(panel).getByRole('status');
    await waitFor(() => {
      expect(status.textContent).toBe('Working…');
    });
    expect(panel.textContent).not.toContain('raw_tool_name');
    expect(panel.textContent).not.toContain('tool-7');
  });

  it('shows the proposal card when the final event carries needs_approval', async () => {
    await renderLoggedIn(
      streamBackend(() => {
        const stream = sseResponse();
        stream.send(
          sseEvent('tool', { id: 'tool-1', name: 'propose_maintenance', status: 'started' }),
        );
        stream.send(
          sseEvent(
            'final',
            body('I propose a work order for robot 5.', { needs_approval: PROPOSAL }),
          ),
        );
        return stream.response;
      }),
    );
    const panel = ask('Does any robot need maintenance?');
    await within(panel).findByText('I propose a work order for robot 5.');
    const card = await within(panel).findByRole('group', { name: 'Maintenance proposal' });
    within(card).getByText(PROPOSAL.summary);
  });

  it('ends the session on a 401 inside the stream', async () => {
    await renderLoggedIn(
      streamBackend(() => {
        const stream = sseResponse();
        stream.send(sseEvent('final', streamProblem(401, 'Unauthorized')));
        return stream.response;
      }),
    );
    ask('Who am I?');
    await screen.findByText('Your session ended. Log in again to continue.');
    screen.getByRole('button', { name: 'Log in' });
  });

  it.each([
    [503, ASSISTANT_UNAVAILABLE],
    [504, ASSISTANT_TIMED_OUT],
  ])(
    'shows the error of a %i inside the stream and asks again on "Try again"',
    async (code, text) => {
      let count = 0;
      const fetchMock = await renderLoggedIn(
        streamBackend(() => {
          count += 1;
          const stream = sseResponse();
          stream.send(
            sseEvent(
              'final',
              count === 1 ? streamProblem(code, 'Error') : body('Second time lucky.'),
            ),
          );
          return stream.response;
        }),
      );
      const panel = ask('Anything wrong?');
      const alert = await within(panel).findByRole('alert');
      expect(alert.textContent).toBe(text);
      expect(within(panel).getByLabelText<HTMLTextAreaElement>('Your question').value).toBe(
        'Anything wrong?',
      );

      fireEvent.click(within(panel).getByRole('button', { name: 'Try again' }));
      await within(panel).findByText('Second time lucky.');
      expect(within(panel).queryByRole('alert')).toBeNull();
      expect(within(panel).queryByRole('button', { name: 'Try again' })).toBeNull();
      const bodies = calls(fetchMock, CHAT_STREAM_PATH).map(([, init]) => jsonBody(init));
      expect(bodies).toEqual([
        { message: 'Anything wrong?', history: [] },
        { message: 'Anything wrong?', history: [] },
      ]);
      expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
    },
  );

  it('keeps a new draft when "Try again" sends the failed question', async () => {
    let count = 0;
    const fetchMock = await renderLoggedIn(
      streamBackend(() => {
        count += 1;
        const stream = sseResponse();
        stream.send(
          sseEvent('final', count === 1 ? streamProblem(503, 'Error') : body('Back again.')),
        );
        return stream.response;
      }),
    );
    const panel = ask('Anything wrong?');
    await within(panel).findByRole('alert');
    const input = within(panel).getByLabelText<HTMLTextAreaElement>('Your question');
    fireEvent.change(input, { target: { value: 'A different question' } });
    fireEvent.click(within(panel).getByRole('button', { name: 'Try again' }));
    await within(panel).findByText('Back again.');
    expect(input.value).toBe('A different question');
    expect(jsonBody(calls(fetchMock, CHAT_STREAM_PATH)[1]?.[1])).toEqual({
      message: 'Anything wrong?',
      history: [],
    });
  });

  it('says the service cannot be reached when the stream ends without a final event', async () => {
    const fetchMock = await renderLoggedIn(
      streamBackend(() => {
        const stream = sseResponse();
        stream.send(
          sseEvent('tool', { id: 'tool-1', name: 'get_fleet_live_state', status: 'started' }),
        );
        stream.close();
        return stream.response;
      }),
    );
    const panel = ask('Anything wrong?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(ASSISTANT_UNREACHABLE);
    within(panel).getByRole('button', { name: 'Try again' });
    // Never asked twice behind the user's back.
    expect(calls(fetchMock, CHAT_PATH)).toHaveLength(0);
  });

  it('shows the pending proposal of a nested 409 problem inside the stream', async () => {
    await renderLoggedIn(
      streamBackend(
        cannedStream([
          sseEvent('final', streamProblem(409, 'Conflict', { needs_approval: PROPOSAL })),
        ]),
      ),
    );
    const panel = ask('Which robot has the lowest battery?');
    await within(panel).findByRole('group', { name: 'Maintenance proposal' });
    expect((await within(panel).findByRole('alert')).textContent).toBe(DECIDE_FIRST);
    expect(within(panel).queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it.each([
    ['not JSON', 'event: final\ndata: {not json\n\n'],
    ['an error without a status', sseEvent('final', { status: 'error', problem: { title: 'x' } })],
    ['a body without an answer', sseEvent('final', { refused: false })],
  ])('says the answer is not understood when the final event is %s', async (_case, event) => {
    await renderLoggedIn(streamBackend(cannedStream([event])));
    const panel = ask('Anything wrong?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(NOT_UNDERSTOOD);
  });

  it('says the answer is not understood when one event exceeds the size limit', async () => {
    await renderLoggedIn(streamBackend(cannedStream([`data: ${'x'.repeat(MAX_EVENT_CHARS + 1)}`])));
    const panel = ask('Anything wrong?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(NOT_UNDERSTOOD);
  });

  it('aborts the streamed question when the panel unmounts (log out)', async () => {
    const { handler, last } = manualStreams();
    const fetchMock = await renderLoggedIn(handler);
    ask('Which robots are moving?');
    await waitFor(() => {
      expect(last()).toBeDefined();
    });
    const signal = calls(fetchMock, CHAT_STREAM_PATH)[0]?.[1]?.signal;
    expect(signal?.aborted).toBe(false);
    fireEvent.click(screen.getByRole('button', { name: 'Log out' }));
    await screen.findByRole('button', { name: 'Log in' });
    expect(signal?.aborted).toBe(true);
    await waitFor(() => {
      expect(last()?.isCancelled()).toBe(true);
    });
  });
});
