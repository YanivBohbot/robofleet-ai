import { QueryClientProvider, onlineManager } from '@tanstack/react-query';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { createQueryClient } from '../App';
import type { Mission } from '../api/missions';
import { AuthProvider } from '../auth/AuthContext';
import { SAFETY_TIMEOUT_MS } from '../control/useSafetyCommands';
import {
  jsonBody,
  jsonResponse,
  missionFixture,
  problem,
  snapshotFixture,
  snapshotWithConnectivity,
  stubFetch,
} from '../test/fixtures';
import { backendAs, renderLoggedIn } from '../test/renderApp';
import { OperationsView } from './OperationsView';

// jsdom has no WebGL: the overview opens on the 2D map, and the 3D chunk is never loaded.
vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

const ROBOT_1 = 'rbt-sim-amr-0001';
const STOP_1 = `/api/v1/robots/${ROBOT_1}/emergency-stop`;
const RESET_1 = `${STOP_1}/reset`;

type Extra = Parameters<typeof backendAs>[1];
type FetchMock = Awaited<ReturnType<typeof renderLoggedIn>>;

afterEach(() => {
  onlineManager.setOnline(true);
});

/** An answer that never comes, unless the page gives up. */
function hang(init?: RequestInit): Promise<Response> {
  return new Promise((_resolve, reject) => {
    init?.signal?.addEventListener('abort', () => {
      reject(new DOMException('The operation timed out.', 'TimeoutError'));
    });
  });
}

function confirmation(robotId = ROBOT_1): Response {
  return jsonResponse(200, { command_id: 'c-1', robot_id: robotId, result: 'ACCEPTED' });
}

function posts(fetchMock: FetchMock, path: string) {
  return fetchMock.mock.calls.filter(([url, init]) => url === path && init?.method === 'POST');
}

/** Logs in as an operator, who lands on Operations, and selects Robot 1. */
async function openRobot1(extra: Extra = null): Promise<FetchMock> {
  const fetchMock = await renderLoggedIn(backendAs('FLEET_OPERATOR', extra));
  fireEvent.click(await screen.findByRole('button', { name: `R1, ${ROBOT_1}` }));
  return fetchMock;
}

function stopButton(): HTMLButtonElement {
  return screen.getByRole<HTMLButtonElement>('button', { name: 'Emergency stop Robot 1' });
}

/** Answers the missions routes: the list, and one answer to a new mission. */
function missionsBackend(
  missions: Mission[],
  onCreate?: () => Response | Promise<Response>,
): Extra {
  return (url, init) => {
    if (url.startsWith('/api/v1/missions?')) {
      return jsonResponse(200, { items: missions });
    }
    return url === '/api/v1/missions' && init?.method === 'POST' ? onCreate?.() : undefined;
  };
}

describe('send a robot to a point', () => {
  it('takes a click on the map as a target, and sends it only with the Send button', async () => {
    const fetchMock = await openRobot1(
      missionsBackend([], () =>
        jsonResponse(201, missionFixture({ target: { x_m: 20.3, y_m: 5 } })),
      ),
    );
    expect(screen.queryByTestId('choose-point')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));

    // The map is displayed at half its size, 100 px from the left and 50 px from the top.
    vi.spyOn(SVGElement.prototype, 'getBoundingClientRect').mockReturnValue(
      new DOMRect(100, 50, 428, 278),
    );
    // 28 + 20.3 * 20 = 434 and 28 + (25 - 5) * 20 = 428 in SVG units.
    fireEvent.click(screen.getByTestId('choose-point'), {
      clientX: 100 + 434 / 2,
      clientY: 50 + 428 / 2,
    });
    expect(screen.getByLabelText<HTMLInputElement>('x east (m)').value).toBe('20.3');
    const send = screen.getByRole('button', { name: 'Send R1 to (20.3, 5.0)' });
    expect(posts(fetchMock, '/api/v1/missions')).toHaveLength(0);

    fireEvent.click(send);
    await waitFor(() => {
      expect(posts(fetchMock, '/api/v1/missions')).toHaveLength(1);
    });
    expect(jsonBody(posts(fetchMock, '/api/v1/missions')[0]?.[1])).toEqual({
      robot_id: ROBOT_1,
      target: { x_m: 20.3, y_m: 5 },
    });
    await waitFor(() => {
      expect(screen.queryByRole('form', { name: 'Choose a point for R1' })).toBeNull();
    });
  });

  it('works without the mouse: points A to E, or the two number fields', async () => {
    await openRobot1();
    fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));
    const form = screen.getByRole('form', { name: 'Choose a point for R1' });
    expect(within(form).getByRole<HTMLButtonElement>('button', { name: 'Send R1' }).disabled).toBe(
      true,
    );

    fireEvent.click(within(form).getByRole('button', { name: 'Point C (30.0, 20.0)' }));
    within(form).getByRole('button', { name: 'Send R1 to (30.0, 20.0)' });

    fireEvent.change(within(form).getByLabelText('x east (m)'), { target: { value: '41' } });
    within(form).getByText(/Outside the floor/);
    expect(within(form).getByRole<HTMLButtonElement>('button', { name: 'Send R1' }).disabled).toBe(
      true,
    );
  });

  it('leaves the choose mode with Escape, with Cancel, or when another robot is selected', async () => {
    await openRobot1();
    const open = () => {
      fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));
      screen.getByTestId('choose-point');
    };
    open();
    fireEvent.keyDown(document.body, { key: 'Escape' });
    expect(screen.queryByTestId('choose-point')).toBeNull();
    open();
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(screen.queryByTestId('choose-point')).toBeNull();
    open();
    fireEvent.click(screen.getByRole('button', { name: 'R3, rbt-sim-amr-0003' }));
    expect(screen.queryByTestId('choose-point')).toBeNull();
    // Coming back does not bring the old point back.
    fireEvent.click(screen.getByRole('button', { name: `R1, ${ROBOT_1}` }));
    expect(screen.queryByTestId('choose-point')).toBeNull();
  });

  it('cannot be left while the mission is being sent: closing the form would not stop it', async () => {
    await openRobot1((url, init) => missionsBackend([], () => hang(init))?.(url, init));
    fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));
    fireEvent.click(screen.getByRole('button', { name: 'Point A (10.0, 5.0)' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send R1 to (10.0, 5.0)' }));
    await screen.findByRole('button', { name: 'Sending…' });
    for (const name of ['Cancel', 'Send to a point']) {
      expect(screen.getByRole<HTMLButtonElement>('button', { name }).disabled).toBe(true);
    }
    fireEvent.keyDown(document.body, { key: 'Escape' });
    screen.getByRole('button', { name: 'Sending…' });
  });

  it('shows why the API refused, and keeps the chosen point', async () => {
    await openRobot1(
      missionsBackend([], () =>
        problem(409, 'Conflict', 'Robot 1 cannot take a mission: battery.'),
      ),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));
    fireEvent.click(screen.getByRole('button', { name: 'Point A (10.0, 5.0)' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send R1 to (10.0, 5.0)' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('Robot 1 cannot take a mission: battery.');
    screen.getByRole('button', { name: 'Send R1 to (10.0, 5.0)' });
  });
});

describe('follow and cancel a mission', () => {
  it('waits for the robot to confirm', async () => {
    await openRobot1(missionsBackend([missionFixture({ state: 'ASSIGNED' })]));
    await screen.findByText('Waiting for the robot to confirm');
    screen.getByRole('button', { name: 'Cancel mission' });
    expect(screen.queryByRole('button', { name: 'Send to a point' })).toBeNull();
  });

  it('shows the live progress of this mission, never the progress of another one', async () => {
    const mission = missionFixture();
    const live = snapshotFixture();
    const first = live.items[0];
    if (first === undefined) throw new Error('no robot in the fixture');
    first.mission_id = 'msn-older';
    first.mission_progress_percent = 88;
    await openRobot1((url, init) =>
      url === '/api/v1/robots/live'
        ? jsonResponse(200, live)
        : missionsBackend([mission])?.(url, init),
    );
    const panel = await screen.findByRole('region', { name: 'Mission of Robot 1' });
    await within(panel).findByText('On its way');
    within(panel).getByText('To C (30.0, 20.0), in metres');
    expect(within(panel).queryByText('88 %')).toBeNull();

    first.mission_id = mission.mission_id;
    first.mission_progress_percent = 34;
    await within(panel).findByText('34 %');
  });

  it('cancels, and says it when the robot did not confirm', async () => {
    const mission = missionFixture();
    const path = `/api/v1/missions/${mission.mission_id}/cancel`;
    const fetchMock = await openRobot1((url, init) =>
      url === path
        ? problem(504, 'Gateway Timeout', 'It may still be on its way.')
        : missionsBackend([mission])?.(url, init),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel mission' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('It may still be on its way.');
    expect(posts(fetchMock, path)).toHaveLength(1);
    screen.getByText('On its way', { selector: '.active-mission__state' });
  });

  it('keeps the requests of two robots apart', async () => {
    const second = missionFixture({
      mission_id: '0b6f1c1e-7a52-4c1e-9d0a-000000000002',
      robot_id: 'rbt-sim-amr-0003',
    });
    await openRobot1((url, init) =>
      url.endsWith('/cancel')
        ? hang(init)
        : missionsBackend([missionFixture(), second])?.(url, init),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel mission' }));
    await screen.findByRole('button', { name: 'Cancelling…' });
    fireEvent.click(screen.getByRole('button', { name: 'R3, rbt-sim-amr-0003' }));
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Cancel mission' }).disabled).toBe(
      false,
    );
  });

  it('forgets an unconfirmed cancel once the mission has ended', async () => {
    const missions = [missionFixture()];
    await openRobot1((url, init) =>
      url.endsWith('/cancel')
        ? problem(504, 'Gateway Timeout', 'It may still be on its way.')
        : missionsBackend(missions)?.(url, init),
    );
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel mission' }));
    await screen.findByRole('alert');
    missions[0] = missionFixture({ state: 'COMPLETED' });
    await waitFor(() => {
      expect(screen.queryByRole('alert')).toBeNull();
    });
  });

  it('lists the last missions with the reason of a failure in plain words', async () => {
    await openRobot1(
      missionsBackend([
        missionFixture({ state: 'FAILED', failure_reason: 'low_battery' }),
        missionFixture({
          mission_id: '0b6f1c1e-7a52-4c1e-9d0a-000000000002',
          robot_id: 'rbt-sim-amr-0003',
          target: { x_m: 1.5, y_m: 2 },
          state: 'COMPLETED',
        }),
      ]),
    );
    const list = await screen.findByRole('list', { name: 'Last missions' });
    const [failed, completed] = within(list).getAllByRole('listitem');
    expect(failed?.textContent).toContain('R1 to C (30.0, 20.0)');
    expect(failed?.textContent).toContain('The battery is too low.');
    expect(completed?.textContent).toContain('R3 to (1.5, 2.0)');
    expect(completed?.textContent).toContain('Arrived');
  });
});

describe('emergency stop', () => {
  it('stays enabled and sends when no robot is sending data', async () => {
    const fetchMock = await openRobot1((url) => {
      if (url === '/api/v1/robots/live') {
        return jsonResponse(200, snapshotWithConnectivity('STALE'));
      }
      return url === STOP_1 ? confirmation() : undefined;
    });
    screen.getByText(/No robot is sending data/);
    expect(stopButton().disabled).toBe(false);
    fireEvent.click(stopButton());
    await waitFor(() => {
      expect(posts(fetchMock, STOP_1)).toHaveLength(1);
    });
  });

  it('sends on one click, and shows the confirmation of the robot, not a stopped robot', async () => {
    let answer: (response: Response) => void = () => undefined;
    const fetchMock = await openRobot1((url) =>
      url === STOP_1
        ? new Promise<Response>((resolve) => {
            answer = resolve;
          })
        : undefined,
    );
    fireEvent.click(stopButton());
    await waitFor(() => {
      expect(posts(fetchMock, STOP_1)).toHaveLength(1);
    });
    screen.getByText('Robot 1: sending the stop, not confirmed yet.');
    const panel = screen.getByRole('region', { name: 'Robot 1' });
    expect(within(panel).queryByText('E-stopped')).toBeNull();

    answer(confirmation());
    await screen.findByText(/^Robot 1 confirmed the stop at/);
    // The live state still says "Moving": the page shows it as it is.
    within(panel).getByText('Moving');
    expect(within(panel).queryByText('E-stopped')).toBeNull();
  });

  it.each([
    [
      504,
      'Robot rbt-sim-amr-0001 did not confirm in time. It may still be moving.',
      'Not confirmed: it may still be moving',
    ],
    [
      503,
      'Robot rbt-sim-amr-0001 is not connected: the command was not sent.',
      'Not connected: nothing was sent',
    ],
  ])('shows a %i in an alert that stays with its robot', async (status, detail, headline) => {
    await openRobot1((url) => (url === STOP_1 ? problem(status, 'Error', detail) : undefined));
    fireEvent.click(stopButton());
    const alert = await screen.findByRole('alert');
    within(alert).getByText(headline);
    within(alert).getByText(detail);
    expect(screen.queryByText(/confirmed the stop/)).toBeNull();

    // Still there, with the name of its robot, after another robot or another tab is chosen.
    fireEvent.click(screen.getByRole('button', { name: 'R3, rbt-sim-amr-0003' }));
    expect(screen.getByRole('alert').textContent).toContain('Robot 1');
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }));
    expect(screen.getByRole('alert').textContent).toContain(headline);
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('works in choose mode and while a mission request hangs', async () => {
    const fetchMock = await openRobot1((url, init) =>
      url === STOP_1 ? confirmation() : missionsBackend([], () => hang(init))?.(url, init),
    );
    fireEvent.click(screen.getByRole('button', { name: 'Send to a point' }));
    fireEvent.click(screen.getByRole('button', { name: 'Point C (30.0, 20.0)' }));
    fireEvent.click(screen.getByRole('button', { name: 'Send R1 to (30.0, 20.0)' }));
    await screen.findByRole('button', { name: 'Sending…' });

    expect(stopButton().disabled).toBe(false);
    fireEvent.click(stopButton());
    await screen.findByText(/^Robot 1 confirmed the stop at/);
    expect(posts(fetchMock, STOP_1)).toHaveLength(1);
  });

  it('sends again while an earlier stop hangs, and gives up on the hung one', async () => {
    const giveUps: AbortController[] = [];
    const timeout = vi.spyOn(AbortSignal, 'timeout').mockImplementation(() => {
      const controller = new AbortController();
      giveUps.push(controller);
      return controller.signal;
    });
    let answers = 0;
    await openRobot1((url, init) => {
      if (url !== STOP_1) return undefined;
      answers += 1;
      return answers === 1 ? hang(init) : confirmation();
    });
    fireEvent.click(stopButton());
    await screen.findByText('Robot 1: sending the stop, not confirmed yet.');
    expect(timeout).toHaveBeenCalledWith(SAFETY_TIMEOUT_MS.stop);
    expect(SAFETY_TIMEOUT_MS.stop).toBeGreaterThan(2000);

    fireEvent.click(stopButton());
    await screen.findByText(/^Robot 1 confirmed the stop at/);

    // The first request ends after the second was confirmed: it must not hide the confirmation.
    giveUps[0]?.abort();
    await new Promise((resolve) => setTimeout(resolve, 50));
    screen.getByText(/^Robot 1 confirmed the stop at/);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says "not confirmed" when the backend never answers', async () => {
    const giveUp = new AbortController();
    vi.spyOn(AbortSignal, 'timeout').mockReturnValue(giveUp.signal);
    await openRobot1((url, init) => (url === STOP_1 ? hang(init) : undefined));
    fireEvent.click(stopButton());
    await screen.findByText('Robot 1: sending the stop, not confirmed yet.');
    giveUp.abort();
    const alert = await screen.findByRole('alert');
    within(alert).getByText('Not confirmed: it may still be moving');
  });

  it('never keeps a stop for later when the browser is offline', async () => {
    const fetchMock = await openRobot1((url) =>
      url === STOP_1 ? Promise.reject(new TypeError('Failed to fetch')) : undefined,
    );
    onlineManager.setOnline(false);
    fireEvent.click(stopButton());
    await screen.findByText('Not confirmed: it may still be moving');
    expect(posts(fetchMock, STOP_1)).toHaveLength(1);
  });

  it('asks before the reset, and says that the robot moves again', async () => {
    const live = snapshotFixture();
    const first = live.items[0];
    if (first === undefined) throw new Error('no robot in the fixture');
    first.operational_status = 'EMERGENCY_STOPPED';
    const fetchMock = await openRobot1((url) => {
      if (url === '/api/v1/robots/live') return jsonResponse(200, live);
      return url === RESET_1 ? confirmation() : undefined;
    });
    fireEvent.click(screen.getByRole('button', { name: 'Reset the emergency stop' }));
    screen.getByText('moves again at once');
    expect(posts(fetchMock, RESET_1)).toHaveLength(0);
    // The question never hides the stop.
    expect(stopButton().disabled).toBe(false);

    fireEvent.click(screen.getByRole('button', { name: 'Keep it stopped' }));
    expect(posts(fetchMock, RESET_1)).toHaveLength(0);
    fireEvent.click(screen.getByRole('button', { name: 'Reset the emergency stop' }));
    fireEvent.click(screen.getByRole('button', { name: 'Yes, reset Robot 1' }));
    await screen.findByText(/^Robot 1 confirmed the reset at/);
    expect(posts(fetchMock, RESET_1)).toHaveLength(1);
  });
});

describe('roles', () => {
  it('shows the missions without any control to a role that may not command', async () => {
    stubFetch(() => jsonResponse(200, { items: [missionFixture()] }));
    render(
      <QueryClientProvider client={createQueryClient()}>
        <AuthProvider>
          <OperationsView
            items={snapshotFixture().items}
            newestMs={null}
            hasData
            isError={false}
            selectedId={ROBOT_1}
            onSelect={() => undefined}
            canCommand={false}
            safety={{ reports: [], send: () => undefined, dismiss: () => undefined }}
          />
        </AuthProvider>
      </QueryClientProvider>,
    );
    await screen.findByText('On its way', { selector: '.active-mission__state' });
    screen.getByRole('list', { name: 'Last missions' });
    for (const name of [/emergency stop/i, /send/i, /cancel/i]) {
      expect(screen.queryByRole('button', { name })).toBeNull();
    }
  });
});
