import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { LOGIN_OK, jsonBody, jsonResponse, problem, snapshotFixture } from '../test/fixtures';
import { backend, renderLoggedIn } from '../test/renderApp';

// jsdom has no WebGL: the overview opens on the 2D map, and the 3D chunk is never loaded.
vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

type Override = Parameters<typeof backend>[0];

/** The default backend, logged in with `role`, plus `extra` answers. */
function backendAs(role: string, extra: Override = null) {
  return backend((url, init) => {
    if (url === '/api/v1/auth/login') {
      return jsonResponse(200, { ...LOGIN_OK, role });
    }
    return extra?.(url, init);
  });
}

function tabNames(): string[] {
  return screen.queryAllByRole('tab').map((tab) => tab.textContent);
}

const ROBOT = {
  robot_id: 'rbt-sim-amr-0001',
  serial_number: 'SIM-AMR-0001',
  model: 'sim-amr-v1',
  site_id: 'warehouse-1',
  capabilities: ['navigate', 'transport'],
  firmware_version: null,
  software_version: '0.1.0',
  lifecycle_state: 'ACTIVE',
  registered_at: '2026-12-09T10:00:00.000Z',
};

describe('views by role', () => {
  it('shows the observer the overview only, with no tabs and a read-only label', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    expect(screen.queryByRole('tablist')).toBeNull();
    screen.getByText('Read-only access');
    await screen.findByRole('table', { name: 'Fleet' });
    screen.getByRole('region', { name: 'Assistant' });
  });

  it('shows the admin every tab, on the overview', async () => {
    await renderLoggedIn(backendAs('ADMIN'));
    expect(tabNames()).toEqual([
      'Overview',
      'Operations',
      'Maintenance',
      'Diagnostics',
      'Registry',
    ]);
    expect(screen.getByRole('tab', { name: 'Overview' }).getAttribute('aria-selected')).toBe(
      'true',
    );
    expect(screen.queryByText('Read-only access')).toBeNull();
    const panel = screen.getByRole('tabpanel');
    expect(panel.getAttribute('aria-labelledby')).toBe(
      screen.getByRole('tab', { name: 'Overview' }).id,
    );
  });

  it.each([
    ['FLEET_OPERATOR', 'Operations'],
    ['MAINTENANCE_ENGINEER', 'Maintenance'],
    ['ROBOTICS_ENGINEER', 'Diagnostics'],
  ])('lands %s on its home tab, and never renders the registry tab', async (role, home) => {
    await renderLoggedIn(
      backendAs(role, (url) =>
        url.startsWith('/api/v1/robots/rbt-') ? jsonResponse(200, ROBOT) : undefined,
      ),
    );
    expect(tabNames()).toEqual(['Overview', home]);
    expect(screen.getByRole('tab', { name: home }).getAttribute('aria-selected')).toBe('true');
    expect(screen.queryByRole('tab', { name: 'Registry' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Register robot' })).toBeNull();
  });
});

describe('view tabs', () => {
  it('moves with the arrow keys, Home and End, with a roving tabindex', async () => {
    await renderLoggedIn(
      backendAs('ADMIN', (url) =>
        url.startsWith('/api/v1/robots?')
          ? jsonResponse(200, { items: [], next_cursor: null })
          : undefined,
      ),
    );
    const overview = screen.getByRole('tab', { name: 'Overview' });
    overview.focus();

    fireEvent.keyDown(overview, { key: 'ArrowRight' });
    const operations = screen.getByRole('tab', { name: 'Operations' });
    expect(operations.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(operations);
    expect(operations.tabIndex).toBe(0);
    expect(overview.tabIndex).toBe(-1);
    // The table needs the first live snapshot, which may not have arrived yet.
    await screen.findByRole('table', { name: 'Robots by activity' });

    fireEvent.keyDown(operations, { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(overview);

    fireEvent.keyDown(overview, { key: 'ArrowLeft' });
    expect(document.activeElement).toBe(screen.getByRole('tab', { name: 'Registry' }));

    fireEvent.keyDown(document.activeElement as Element, { key: 'Home' });
    expect(document.activeElement).toBe(overview);
    fireEvent.keyDown(overview, { key: 'End' });
    expect(screen.getByRole('tab', { name: 'Registry' }).getAttribute('aria-selected')).toBe(
      'true',
    );
  });

  it('keeps the overview mounted, so the selected robot survives a tab switch', async () => {
    await renderLoggedIn(backendAs('ADMIN'));
    fireEvent.click(
      await screen.findByRole('button', { name: 'rbt-sim-amr-0003', pressed: false }),
    );
    fireEvent.click(screen.getByRole('tab', { name: 'Maintenance' }));
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }));
    screen.getByRole('region', { name: 'rbt-sim-amr-0003' });
  });
});

describe('operations view', () => {
  it('lists robots in motion first and says commands are not implemented, with no controls', async () => {
    await renderLoggedIn(backendAs('FLEET_OPERATOR'));
    const table = await screen.findByRole('table', { name: 'Robots by activity' });
    const ids = within(table)
      .getAllByRole('row')
      .map((row) => row.getAttribute('data-robot-id'))
      .filter((id) => id !== null);
    expect(ids).toEqual([
      'rbt-sim-amr-0004',
      'rbt-sim-amr-0001',
      'rbt-sim-amr-0002',
      'rbt-sim-amr-0003',
      'rbt-sim-amr-0005',
    ]);
    within(table).getByText('msn-0042');
    screen.getByRole('heading', { name: 'Commands are not available yet' });
    const panel = screen.getByRole('tabpanel');
    for (const name of [/e-stop/i, /stop/i, /teleop/i, /dispatch/i, /send/i]) {
      expect(within(panel).queryByRole('button', { name })).toBeNull();
    }
  });
});

describe('maintenance view', () => {
  it('shows the watchlist worst first, with reasons in words', async () => {
    await renderLoggedIn(backendAs('MAINTENANCE_ENGINEER'));
    const list = await screen.findByRole('list', { name: 'Robots that need attention' });
    const rows = within(list)
      .getAllByRole('listitem')
      .filter((item) => item.hasAttribute('data-robot-id'));
    expect(rows.map((row) => row.getAttribute('data-robot-id'))).toEqual([
      'rbt-sim-amr-0002',
      'rbt-sim-amr-0003',
      'rbt-sim-amr-0005',
    ]);
    within(list).getByText('Battery critical at 12.0 % (under 15 %), charging.');
    within(list).getByText('Possibly stale: 8.0 s behind the newest robot.');
    screen.getByText(/display thresholds for the simulated fleet/);
    const charging = screen.getByRole('region', { name: /Charging/ });
    within(charging).getByText('rbt-sim-amr-0002');
  });
});

describe('diagnostics view', () => {
  it('shows telemetry, the registry record, and the raw JSON as text only', async () => {
    const hostile = '<img src=x onerror="alert(1)">';
    const live = {
      ...snapshotFixture().items[0],
      mission_id: hostile,
      pose: { frame_id: 'map', x_m: 3.5, y_m: 4.25, yaw_rad: Math.PI / 2 },
    };
    const fetchMock = await renderLoggedIn(
      backendAs('ROBOTICS_ENGINEER', (url) => {
        if (url === '/api/v1/robots/rbt-sim-amr-0001/live') {
          return jsonResponse(200, live);
        }
        if (url === '/api/v1/robots/rbt-sim-amr-0001') {
          return jsonResponse(200, ROBOT);
        }
        return undefined;
      }),
    );
    const telemetry = await screen.findByRole('region', { name: 'Telemetry of rbt-sim-amr-0001' });
    await within(telemetry).findByText('1.571 rad, 90.0°');
    within(telemetry).getByText('3.50 m');
    within(telemetry).getByText('4.25 m');
    const record = screen.getByRole('region', { name: 'Registry record' });
    await within(record).findByText('navigate, transport');
    within(record).getByText('not reported');

    const raw = screen.getByRole('region', { name: 'Raw live JSON' });
    const pre = raw.querySelector('pre');
    expect(pre?.textContent).toContain('"mission_id": "<img src=x onerror=\\"alert(1)\\">"');
    expect(document.querySelector('img')).toBeNull();
    // The hostile text is shown as text in the telemetry too.
    within(telemetry).getByText(hostile);

    // Picking another robot requests that robot.
    fireEvent.click(screen.getByRole('button', { name: /rbt-sim-amr-0004/ }));
    await waitFor(() => {
      expect(
        fetchMock.mock.calls.some(([url]) => url === '/api/v1/robots/rbt-sim-amr-0004/live'),
      ).toBe(true);
    });
  });

  it('says so when the robot is not registered (404)', async () => {
    await renderLoggedIn(
      backendAs('ROBOTICS_ENGINEER', (url) =>
        url.startsWith('/api/v1/robots/rbt-') ? problem(404, 'Not Found') : undefined,
      ),
    );
    const alerts = await screen.findAllByText(/This robot is not registered \(404\)/);
    expect(alerts.length).toBeGreaterThan(0);
  });
});

// --- Registry ------------------------------------------------------------------------------------

function fill(label: string, value: string) {
  fireEvent.change(screen.getByLabelText(new RegExp(`^${label}`)), { target: { value } });
}

function fillValidForm() {
  fill('Serial number', 'TEST-UI-0001');
  fill('Model', 'sim-amr-v1');
  fill('Site id', 'warehouse-1');
  fireEvent.click(screen.getByRole('checkbox', { name: 'navigate' }));
}

function submit() {
  fireEvent.click(screen.getByRole('button', { name: 'Register robot' }));
}

/** Logs in as ADMIN with a registry of one page, `post` answering POST /robots. */
async function openRegistry(post: (init: RequestInit | undefined) => Response) {
  const fetchMock = await renderLoggedIn(
    backendAs('ADMIN', (url, init) => {
      if (url === '/api/v1/robots' && init?.method === 'POST') {
        return post(init);
      }
      if (url === '/api/v1/robots?limit=50') {
        return jsonResponse(200, { items: [ROBOT], next_cursor: 'cursor-1' });
      }
      if (url === '/api/v1/robots?limit=50&cursor=cursor-1') {
        return jsonResponse(200, {
          items: [{ ...ROBOT, robot_id: 'rbt-sim-amr-0002', serial_number: 'SIM-AMR-0002' }],
          next_cursor: null,
        });
      }
      return undefined;
    }),
  );
  fireEvent.click(screen.getByRole('tab', { name: 'Registry' }));
  await screen.findByRole('table', { name: 'Registered robots' });
  return fetchMock;
}

function listCalls(fetchMock: Awaited<ReturnType<typeof openRegistry>>): number {
  return fetchMock.mock.calls.filter(([url]) => url === '/api/v1/robots?limit=50').length;
}

function outcome(): HTMLElement {
  return screen.getByRole('group', { name: 'Registration result' });
}

describe('registry view', () => {
  it('pages with Load more', async () => {
    await openRegistry(() => jsonResponse(500, {}));
    const table = screen.getByRole('table', { name: 'Registered robots' });
    expect(within(table).getAllByRole('row')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'Load more' }));
    await waitFor(() => {
      expect(within(table).getAllByRole('row')).toHaveLength(3);
    });
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
  });

  it('validates on the client: no request, errors linked to the fields, focus on the first', async () => {
    const post = vi.fn(() => jsonResponse(201, ROBOT));
    await openRegistry(post);
    fill('Model', 'has space');
    submit();
    const serial = screen.getByLabelText(/^Serial number/);
    expect(document.activeElement).toBe(serial);
    expect(serial.getAttribute('aria-invalid')).toBe('true');
    const describedBy = serial.getAttribute('aria-describedby') ?? '';
    const errorText = describedBy
      .split(' ')
      .map((id) => document.getElementById(id)?.textContent)
      .join(' | ');
    expect(errorText).toContain('Enter a serial number.');
    screen.getByText('1 to 64 characters: letters, digits, and . _ : - (no spaces).');
    expect(post).not.toHaveBeenCalled();
  });

  it('201: says registered, sends the contract body, refreshes the list and focuses the result', async () => {
    const post = vi.fn<(init: RequestInit | undefined) => Response>(() =>
      jsonResponse(201, { ...ROBOT, robot_id: 'rbt-test-ui-0001', serial_number: 'TEST-UI-0001' }),
    );
    const fetchMock = await openRegistry(post);
    const before = listCalls(fetchMock);
    fillValidForm();
    screen.getByText('rbt-test-ui-0001');
    submit();
    await waitFor(() => {
      expect(document.activeElement).toBe(outcome());
    });
    expect(outcome().textContent).toContain('Registered.');
    expect(outcome().textContent).toContain('rbt-test-ui-0001');
    expect(jsonBody(post.mock.calls[0]?.[0])).toEqual({
      serial_number: 'TEST-UI-0001',
      model: 'sim-amr-v1',
      site_id: 'warehouse-1',
      capabilities: ['navigate'],
    });
    await waitFor(() => {
      expect(listCalls(fetchMock)).toBeGreaterThan(before);
    });
    // The form is cleared for the next robot.
    expect(screen.getByLabelText<HTMLInputElement>(/^Serial number/).value).toBe('');
  });

  it('200: says it was already registered with the same data', async () => {
    await openRegistry(() => jsonResponse(200, ROBOT));
    fillValidForm();
    submit();
    await waitFor(() => {
      expect(outcome().textContent).toContain('Already registered with the same data.');
    });
    expect(outcome().textContent).toContain('was not changed');
  });

  it('409: names the differing fields', async () => {
    await openRegistry(() =>
      jsonResponse(409, {
        type: 'about:blank',
        title: 'Conflict',
        status: 409,
        errors: [{ field: 'model', message: 'differs from the registered robot' }],
      }),
    );
    fillValidForm();
    submit();
    await waitFor(() => {
      expect(outcome().textContent).toContain('Conflict.');
    });
    expect(outcome().textContent).toContain('rbt-test-ui-0001 is registered with different data');
    within(outcome()).getByText('model: differs from the registered robot');
    await waitFor(() => {
      expect(document.activeElement).toBe(outcome());
    });
  });

  it('400: puts the server field errors on the fields and focuses the first', async () => {
    await openRegistry(() =>
      jsonResponse(400, {
        type: 'about:blank',
        title: 'Bad Request',
        status: 400,
        detail: 'The request is invalid.',
        errors: [
          { field: 'site_id', message: 'site_id must match the pattern' },
          { message: 'something general' },
        ],
      }),
    );
    fillValidForm();
    submit();
    const site = screen.getByLabelText(/^Site id/);
    await waitFor(() => {
      expect(document.activeElement).toBe(site);
    });
    expect(site.getAttribute('aria-invalid')).toBe('true');
    screen.getByText('The server says: site_id must match the pattern');
    within(outcome()).getByText('something general');
  });

  it('403: says only an admin can register', async () => {
    await openRegistry(() => problem(403, 'Forbidden'));
    fillValidForm();
    submit();
    await waitFor(() => {
      expect(outcome().textContent).toContain('Your role cannot register robots (403)');
    });
  });
});
