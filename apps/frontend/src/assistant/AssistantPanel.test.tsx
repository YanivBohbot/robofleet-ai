import { fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { jsonBody, jsonResponse, problem } from '../test/fixtures';
import { backend, renderLoggedIn } from '../test/renderApp';
import { ASSISTANT_UNAVAILABLE, HISTORY_LIMIT, TOO_MANY_QUESTIONS, toHistory } from './chatApi';
import type { ChatTurn } from './chatApi';

type ChatReply = (body: { message: string; history: unknown[] }) => Response;

function assistantBackend(reply: ChatReply) {
  return backend((url, init) =>
    url === '/assistant/v1/chat'
      ? reply(jsonBody(init) as { message: string; history: unknown[] })
      : undefined,
  );
}

function answer(text: string, refused = false, tools: string[] = []): Response {
  return jsonResponse(200, {
    answer: text,
    refused,
    tools_used: tools,
    correlation_id: '0b7c6f0e-4a1e-4c4f-9d55-6f0f3f7f9a10',
  });
}

function ask(question: string) {
  const panel = screen.getByRole('region', { name: 'Assistant' });
  fireEvent.change(within(panel).getByLabelText('Your question'), {
    target: { value: question },
  });
  fireEvent.click(within(panel).getByRole('button', { name: 'Ask' }));
  return panel;
}

describe('assistant panel', () => {
  it('sends the question with the bearer token and shows the answer with its tools', async () => {
    const fetchMock = await renderLoggedIn(
      assistantBackend(() =>
        answer('rbt-sim-amr-0002 has the lowest battery (12 %).', false, [
          'list_live_states',
          'get_robot_live_state',
        ]),
      ),
    );
    const panel = ask('Which robot has the lowest battery?');
    await within(panel).findByText('rbt-sim-amr-0002 has the lowest battery (12 %).');
    within(panel).getByText('Data used: list_live_states, get_robot_live_state');

    const call = fetchMock.mock.calls.find(([url]) => url === '/assistant/v1/chat');
    const headers = call?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.Authorization).toBe('Bearer test-token');
    expect(jsonBody(call?.[1])).toEqual({
      message: 'Which robot has the lowest battery?',
      history: [],
    });
  });

  it('sends the previous turns as history on the next question', async () => {
    const bodies: { message: string; history: unknown[] }[] = [];
    await renderLoggedIn(
      assistantBackend((body) => {
        bodies.push(body);
        return answer(`answer ${String(bodies.length)}`);
      }),
    );
    const panel = ask('first question');
    await within(panel).findByText('answer 1');
    ask('second question');
    await within(panel).findByText('answer 2');
    expect(bodies[1]?.history).toEqual([
      { role: 'user', content: 'first question' },
      { role: 'assistant', content: 'answer 1' },
    ]);
  });

  it('shows a refused answer with a distinct style and label', async () => {
    await renderLoggedIn(
      assistantBackend(() => answer('I can only read fleet data; I cannot stop robots.', true)),
    );
    const panel = ask('Stop robot 3 now');
    const text = await within(panel).findByText(
      'I can only read fleet data; I cannot stop robots.',
    );
    const turn = text.closest('li');
    expect(turn?.className).toContain('chat__turn--refused');
    expect(turn?.getAttribute('data-refused')).toBe('true');
    within(panel).getByText('Refused: the assistant cannot control robots');
  });

  it('renders an answer as plain text, never as HTML', async () => {
    const payload = '<img src=x onerror="window.__pwned = true"> robot ok';
    await renderLoggedIn(assistantBackend(() => answer(payload)));
    const panel = ask('show me something');
    await within(panel).findByText(payload);
    expect(panel.querySelector('img')).toBeNull();
    expect(document.querySelector('img')).toBeNull();
  });

  it('asks the user to wait on 429 and gives the question back', async () => {
    await renderLoggedIn(assistantBackend(() => problem(429, 'Too Many Requests')));
    const panel = ask('Battery of robot 1?');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(TOO_MANY_QUESTIONS);
    const input = within(panel).getByLabelText<HTMLTextAreaElement>('Your question');
    expect(input.value).toBe('Battery of robot 1?');
  });

  it.each([502, 503, 504])(
    'shows a friendly message when the assistant is down (%i)',
    async (status) => {
      await renderLoggedIn(assistantBackend(() => problem(status, 'Unavailable')));
      const panel = ask('Anything wrong?');
      const alert = await within(panel).findByRole('alert');
      expect(alert.textContent).toBe(ASSISTANT_UNAVAILABLE);
    },
  );

  it('shows the problem detail of a rejected question (422) as text', async () => {
    await renderLoggedIn(
      assistantBackend(() => problem(422, 'Unprocessable Content', 'message is too long')),
    );
    const panel = ask('x');
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(
      'The assistant could not accept this question: message is too long',
    );
  });

  it('ends the session on 401', async () => {
    await renderLoggedIn(assistantBackend(() => problem(401, 'Unauthorized')));
    ask('Who am I?');
    await screen.findByText('Your session ended. Log in again to continue.');
    screen.getByRole('button', { name: 'Log in' });
  });

  it('blocks questions over 1000 characters', async () => {
    await renderLoggedIn(assistantBackend(() => answer('never sent')));
    const panel = screen.getByRole('region', { name: 'Assistant' });
    fireEvent.change(within(panel).getByLabelText('Your question'), {
      target: { value: 'a'.repeat(1001) },
    });
    const button = within(panel).getByRole<HTMLButtonElement>('button', { name: 'Ask' });
    expect(button.disabled).toBe(true);
    within(panel).getByText(/1001 \/ 1000/);
  });
});

describe('toHistory', () => {
  it(`keeps only the last ${String(HISTORY_LIMIT)} turns, role and content only`, () => {
    const turns: ChatTurn[] = Array.from({ length: 12 }, (_, index) => ({
      id: index,
      role: index % 2 === 0 ? 'user' : 'assistant',
      content: `turn ${String(index)}`,
      refused: false,
      toolsUsed: ['x'],
    }));
    const history = toHistory(turns);
    expect(history).toHaveLength(10);
    expect(history[0]).toEqual({ role: 'user', content: 'turn 2' });
    expect(history.at(-1)).toEqual({ role: 'assistant', content: 'turn 11' });
  });

  it('truncates a turn to the service limit of 4000 characters', () => {
    const [item] = toHistory([{ id: 1, role: 'assistant', content: 'a'.repeat(4500) }]);
    expect(item?.content).toHaveLength(4000);
  });
});
