import { fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { DecisionOutcome, NeedsApproval } from '../api/types';
import { LOGIN_OK, jsonBody, jsonResponse, problem } from '../test/fixtures';
import { backend, renderLoggedIn } from '../test/renderApp';
import { APPROVE_PATH, CHAT_PATH } from './chatApi';
import { APPROVE_FORBIDDEN, DECIDE_FIRST, PROPOSAL_GONE } from './chatErrors';

/**
 * The maintenance proposal card (ADR-0020): shown from a chat 200 or 409 that carries
 * `needs_approval`, decided through POST /assistant/v1/chat/approve. Mocked API only.
 */

const PROPOSAL: NeedsApproval = {
  interrupt_id: 'v1:tool_call:tooluse_abc123:6f0f3f7f-9a10-4c4f-9d55-0b7c6f0e4a1e',
  robot_id: 'rbt-sim-amr-0005',
  summary: 'Inspect the drive motor: temperature above 70 °C three times today.',
  priority: 'high',
};

const CORRELATION_ID = '0b7c6f0e-4a1e-4c4f-9d55-6f0f3f7f9a10';

function chatAnswer(text: string, needsApproval: NeedsApproval | null = null): Response {
  return jsonResponse(200, {
    answer: text,
    refused: false,
    tools_used: ['propose_maintenance'],
    correlation_id: CORRELATION_ID,
    ...(needsApproval === null ? {} : { needs_approval: needsApproval }),
  });
}

/** A decision answer: the server's `decision_outcome` plus the model's text (which may be wrong). */
function decisionAnswer(
  text: string,
  outcome: DecisionOutcome | null,
  needsApproval: NeedsApproval | null = null,
): Response {
  return jsonResponse(200, {
    answer: text,
    refused: false,
    tools_used: ['propose_maintenance'],
    correlation_id: CORRELATION_ID,
    ...(outcome === null ? {} : { decision_outcome: outcome }),
    ...(needsApproval === null ? {} : { needs_approval: needsApproval }),
  });
}

const CREATED: DecisionOutcome = {
  decision: 'approve',
  robot_id: 'rbt-sim-amr-0005',
  work_order_created: true,
};

/** The fleet agent's 409 problem: `problem()` drops extensions, so it is built by hand. */
function pendingConflict(needsApproval: NeedsApproval = PROPOSAL): Response {
  return jsonResponse(409, {
    type: 'about:blank',
    title: 'Conflict',
    status: 409,
    detail: 'A maintenance proposal is waiting for a decision: approve or reject it first.',
    instance: CHAT_PATH,
    correlation_id: CORRELATION_ID,
    needs_approval: needsApproval,
  });
}

interface Routes {
  role?: string;
  chat: () => Response;
  approve?: (body: unknown) => Response;
}

/** Routes the chat and approve paths explicitly (the default backend answers 404 to the rest). */
function agentBackend({ role = 'OBSERVER', chat, approve }: Routes) {
  return backend((url, init) => {
    if (url === '/api/v1/auth/login') {
      return jsonResponse(200, { ...LOGIN_OK, role });
    }
    if (url === CHAT_PATH) {
      return chat();
    }
    if (url === APPROVE_PATH) {
      return approve === undefined
        ? jsonResponse(500, { title: 'Internal Server Error', status: 500 })
        : approve(jsonBody(init));
    }
    return undefined;
  });
}

function ask(question: string) {
  // FLEET_OPERATOR, MAINTENANCE_ENGINEER and ADMIN open on another tab: the assistant is on Overview.
  const overview = screen.queryByRole('tab', { name: 'Overview' });
  if (overview !== null && overview.getAttribute('aria-selected') !== 'true') {
    fireEvent.click(overview);
  }
  const panel = screen.getByRole('region', { name: 'Assistant' });
  fireEvent.change(within(panel).getByLabelText('Your question'), {
    target: { value: question },
  });
  fireEvent.click(within(panel).getByRole('button', { name: 'Ask' }));
  return panel;
}

async function findCard(panel: HTMLElement) {
  return within(panel).findByRole('group', { name: 'Maintenance proposal' });
}

function approveCalls(fetchMock: Awaited<ReturnType<typeof renderLoggedIn>>) {
  return fetchMock.mock.calls.filter(([url]) => url === APPROVE_PATH);
}

describe('maintenance proposal card', () => {
  it('shows the proposal of a 200 answer: robot, priority badge, summary and the guarantee', async () => {
    await renderLoggedIn(
      agentBackend({
        chat: () => chatAnswer('I propose a work order for robot 5.', PROPOSAL),
      }),
    );
    const panel = ask('Does any robot need maintenance?');
    await within(panel).findByText('I propose a work order for robot 5.');
    const card = await findCard(panel);
    within(card).getByText('rbt-sim-amr-0005');
    within(card).getByText(PROPOSAL.summary);
    expect(within(card).getByText('High priority').className).toContain('badge--critical');
    within(card).getByText(/Nothing is created until it is approved/);
    // The proposal is not a turn: it is never sent back as history.
    expect(card.closest('li')?.className).toContain('chat__turn--proposal');
  });

  it('shows the pending proposal again on a 409 and gives the question back', async () => {
    await renderLoggedIn(agentBackend({ chat: () => pendingConflict() }));
    const panel = ask('Which robot has the lowest battery?');
    const card = await findCard(panel);
    within(card).getByText(PROPOSAL.summary);
    expect(within(panel).getByRole('alert').textContent).toBe(DECIDE_FIRST);
    const input = within(panel).getByLabelText<HTMLTextAreaElement>('Your question');
    expect(input.value).toBe('Which robot has the lowest battery?');
    // No user turn was added for a question the server did not take.
    expect(
      within(panel).queryByText('Which robot has the lowest battery?', { selector: 'p' }),
    ).toBe(null);
  });

  it('renders a summary that contains HTML as plain text', async () => {
    const summary = '<img src=x onerror="window.__pwned = true"> check the **wheels**';
    await renderLoggedIn(
      agentBackend({ chat: () => chatAnswer('Proposal below.', { ...PROPOSAL, summary }) }),
    );
    const panel = ask('Anything to fix?');
    const card = await findCard(panel);
    within(card).getByText(summary);
    expect(card.querySelector('img')).toBeNull();
    expect(card.querySelector('strong')).toBeNull();
    expect(document.querySelector('img')).toBeNull();
  });

  it.each(['OBSERVER', 'FLEET_OPERATOR'])(
    'hides Approve for %s, who may still reject',
    async (role) => {
      await renderLoggedIn(agentBackend({ role, chat: () => chatAnswer('Proposal.', PROPOSAL) }));
      const card = await findCard(ask('Anything to fix?'));
      expect(within(card).queryByRole('button', { name: 'Approve' })).toBeNull();
      within(card).getByRole('button', { name: 'Reject' });
      within(card).getByText(/Only a maintenance engineer or an admin can approve it/);
    },
  );

  it.each(['MAINTENANCE_ENGINEER', 'ADMIN'])('shows Approve and Reject for %s', async (role) => {
    await renderLoggedIn(agentBackend({ role, chat: () => chatAnswer('Proposal.', PROPOSAL) }));
    const card = await findCard(ask('Anything to fix?'));
    within(card).getByRole('button', { name: 'Approve' });
    within(card).getByRole('button', { name: 'Reject' });
  });

  it('approves with exactly {interrupt_id, decision} and shows the answer next', async () => {
    const fetchMock = await renderLoggedIn(
      agentBackend({
        role: 'MAINTENANCE_ENGINEER',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => decisionAnswer('Work order saved for rbt-sim-amr-0005.', CREATED),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    await within(panel).findByText('Work order saved for rbt-sim-amr-0005.');

    const calls = approveCalls(fetchMock);
    expect(calls).toHaveLength(1);
    expect(calls[0]?.[1]?.method).toBe('POST');
    expect(jsonBody(calls[0]?.[1])).toEqual({
      interrupt_id: PROPOSAL.interrupt_id,
      decision: 'approve',
    });
    const headers = calls[0]?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.Authorization).toBe('Bearer test-token');
    within(panel).getByText('Work order created for rbt-sim-amr-0005.');
    // The card is gone, the decision is in the log, followed by the answer.
    expect(within(panel).queryByRole('group', { name: 'Maintenance proposal' })).toBeNull();
    const texts = Array.from(panel.querySelectorAll('.chat__text')).map((node) => node.textContent);
    expect(texts.slice(-2)).toEqual([
      'Approved the maintenance proposal for rbt-sim-amr-0005.',
      'Work order saved for rbt-sim-amr-0005.',
    ]);
  });

  it('rejects with exactly {interrupt_id, decision} (any role)', async () => {
    const bodies: unknown[] = [];
    await renderLoggedIn(
      agentBackend({
        role: 'OBSERVER',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: (body) => {
          bodies.push(body);
          return decisionAnswer('Understood: no work order was created.', {
            decision: 'reject',
            robot_id: 'rbt-sim-amr-0005',
            work_order_created: false,
          });
        },
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Reject' }));
    await within(panel).findByText('Understood: no work order was created.');
    expect(bodies).toEqual([{ interrupt_id: PROPOSAL.interrupt_id, decision: 'reject' }]);
    within(panel).getByText('Rejected the maintenance proposal for rbt-sim-amr-0005.');
    within(panel).getByText('Proposal for rbt-sim-amr-0005 rejected, nothing created.');
  });

  it('states the outcome from decision_outcome, not from the model text', async () => {
    await renderLoggedIn(
      agentBackend({
        role: 'ADMIN',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        // The model claims success; the server says the insert failed.
        approve: () =>
          decisionAnswer('Done, the work order is saved.', {
            ...CREATED,
            work_order_created: false,
          }),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    await within(panel).findByText('Done, the work order is saved.');
    const line = within(panel).getByText(
      'Approved, but the work order for rbt-sim-amr-0005 could not be saved. Nothing was created.',
    );
    expect(line.className).toContain('badge--warn');
    expect(within(panel).queryByText(/Work order created/)).toBeNull();
  });

  it('warns when a decision answer has no decision_outcome', async () => {
    await renderLoggedIn(
      agentBackend({
        role: 'ADMIN',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => decisionAnswer('Saved!', null),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    await within(panel).findByText('Saved!');
    within(panel).getByText(/The server did not report what this decision did/);
  });

  it('disables both buttons while the decision is in flight', async () => {
    let release: (response: Response) => void = () => undefined;
    await renderLoggedIn(
      agentBackend({ role: 'ADMIN', chat: () => chatAnswer('Proposal.', PROPOSAL) }),
    );
    const panel = ask('Anything to fix?');
    const card = await findCard(panel);
    const pending = new Promise<Response>((resolve) => {
      release = resolve;
    });
    const original = globalThis.fetch;
    vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) =>
      input === APPROVE_PATH ? pending : original(input, init),
    );
    fireEvent.click(within(card).getByRole('button', { name: 'Approve' }));
    await within(card).findByText('Sending your approval…');
    for (const name of ['Approve', 'Reject']) {
      expect(within(card).getByRole<HTMLButtonElement>('button', { name }).disabled).toBe(true);
    }
    expect(within(panel).getByRole<HTMLButtonElement>('button', { name: 'Ask' }).disabled).toBe(
      true,
    );
    release(chatAnswer('Work order saved.'));
    await within(panel).findByText('Work order saved.');
  });

  it('shows a new proposal carried by the decision answer', async () => {
    const next: NeedsApproval = {
      ...PROPOSAL,
      interrupt_id: 'v1:tool_call:tooluse_def456:1',
      robot_id: 'rbt-sim-amr-0003',
      summary: 'Recalibrate the lidar.',
      priority: 'low',
    };
    await renderLoggedIn(
      agentBackend({
        role: 'ADMIN',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => decisionAnswer('Saved. One more proposal below.', CREATED, next),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    await within(panel).findByText('Saved. One more proposal below.');
    const card = await findCard(panel);
    within(card).getByText('Recalibrate the lidar.');
    expect(within(card).getByText('Low priority').className).toContain('badge--neutral');
  });

  it('explains a 403 on approve and keeps the card so the user can reject', async () => {
    await renderLoggedIn(
      agentBackend({
        role: 'ADMIN',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => problem(403, 'Forbidden', 'This account may not approve maintenance.'),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(APPROVE_FORBIDDEN);
    const card = await findCard(panel);
    expect(within(card).getByRole<HTMLButtonElement>('button', { name: 'Reject' }).disabled).toBe(
      false,
    );
  });

  it('explains a 404 on a decision and removes the stale card', async () => {
    await renderLoggedIn(
      agentBackend({
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => problem(404, 'Not Found', 'No pending maintenance proposal has this id.'),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Reject' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(PROPOSAL_GONE);
    expect(within(panel).queryByRole('group', { name: 'Maintenance proposal' })).toBeNull();
  });

  it('explains a 409 on a decision', async () => {
    await renderLoggedIn(
      agentBackend({
        role: 'ADMIN',
        chat: () => chatAnswer('Proposal.', PROPOSAL),
        approve: () => pendingConflict(),
      }),
    );
    const panel = ask('Anything to fix?');
    fireEvent.click(within(await findCard(panel)).getByRole('button', { name: 'Approve' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toBe(DECIDE_FIRST);
    await findCard(panel);
  });

  it('keeps the pending proposal on "New conversation"', async () => {
    await renderLoggedIn(agentBackend({ chat: () => chatAnswer('Proposal.', PROPOSAL) }));
    const panel = ask('Anything to fix?');
    await findCard(panel);
    fireEvent.click(within(panel).getByRole('button', { name: 'New conversation' }));
    expect(within(panel).queryByText('Proposal.')).toBeNull();
    await findCard(panel);
  });
});
