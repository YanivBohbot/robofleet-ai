import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import type { LiveSnapshot } from '../api/types';
import { hasWebGL } from '../fleet3d/webgl';
import {
  LOGIN_OK,
  jsonResponse,
  problem,
  snapshotFixture,
  snapshotWithConnectivity,
} from '../test/fixtures';
import { backend, renderApp, renderLoggedIn, submitLogin } from '../test/renderApp';
import type { WarehouseMapProps } from '../floorMap/WarehouseMap';

// jsdom has no WebGL: stand in for the lazy 3D chunk and the WebGL probe.
vi.mock('../fleet3d/Warehouse3D', () => ({
  default: ({ items, onSelect }: WarehouseMapProps) => (
    <div data-testid="warehouse-3d">
      {`${String(items.length)} robots in 3D`}
      <button
        type="button"
        onClick={() => {
          onSelect('rbt-sim-amr-0004');
        }}
      >
        Pick robot 4 in 3D
      </button>
    </div>
  ),
}));
vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => true) }));

beforeEach(() => {
  vi.mocked(hasWebGL).mockReturnValue(true);
});

function toggle() {
  return screen.getByRole('group', { name: 'Floor view' });
}

/** The 3D view is the default: switch to the 2D map and return it. */
async function show2DMap() {
  fireEvent.click(
    within(await screen.findByRole('group', { name: 'Floor view' })).getByRole('button', {
      name: '2D map',
    }),
  );
  return screen.findByRole('group', { name: /Warehouse floor map/ });
}

describe('dashboard', () => {
  it('draws every robot with a known pose on the map and selects one by click', async () => {
    await renderLoggedIn(backend());
    const map = await show2DMap();
    const markers = within(map).getAllByRole('button');
    // The fixture's 5th robot has no pose yet.
    expect(markers).toHaveLength(4);
    screen.getByText(/1 robot without a known position is not drawn/);

    const third = within(map).getByRole('button', { name: /rbt-sim-amr-0003/ });
    expect(third.getAttribute('aria-label')).toContain('possibly stale');
    fireEvent.click(third);
    expect(third.getAttribute('aria-pressed')).toBe('true');
    const detail = screen.getByRole('region', { name: 'rbt-sim-amr-0003' });
    within(detail).getByText('x 10.00 m, y 5.00 m');
    within(detail).getByText('0.000 rad (0°)');
  });

  it('selects a robot from the keyboard on the map', async () => {
    await renderLoggedIn(backend());
    const map = await show2DMap();
    const first = within(map).getByRole('button', { name: /rbt-sim-amr-0001/ });
    fireEvent.keyDown(first, { key: 'Enter' });
    screen.getByRole('region', { name: 'rbt-sim-amr-0001' });
  });

  it('shows an error banner when the live state is unavailable (503)', async () => {
    renderApp(
      backend((url) =>
        url === '/api/v1/robots/live' ? problem(503, 'Service Unavailable') : undefined,
      ),
    );
    submitLogin();
    const banner = await screen.findByText(/Live state is unavailable/);
    expect(banner.getAttribute('role')).toBe('alert');
  });

  it('goes back to the login screen with a notice on any 401 from the API', async () => {
    renderApp(
      backend((url) =>
        url === '/api/v1/robots/live'
          ? problem(401, 'Unauthorized')
          : url === '/api/v1/auth/login'
            ? jsonResponse(200, LOGIN_OK)
            : undefined,
      ),
    );
    submitLogin();
    await screen.findByText('Your session ended. Log in again to continue.');
    screen.getByRole('button', { name: 'Log in' });
    expect(screen.queryByRole('button', { name: 'Log out' })).toBeNull();
  });

  it('logs out on request and forgets the snapshot', async () => {
    await renderLoggedIn(backend());
    await screen.findByRole('table', { name: 'Fleet' });
    fireEvent.click(screen.getByRole('button', { name: 'Log out' }));
    screen.getByRole('button', { name: 'Log in' });
    expect(screen.queryByRole('table', { name: 'Fleet' })).toBeNull();
  });
});

describe('KPI strip', () => {
  function kpi(strip: HTMLElement, label: string): HTMLElement {
    const term = within(strip).getByText(label, { selector: 'dt' });
    const cell = term.parentElement;
    if (cell === null) {
      throw new Error(`no cell for ${label}`);
    }
    return cell;
  }

  it('summarises the snapshot and has no live region', async () => {
    await renderLoggedIn(backend());
    const strip = await screen.findByRole('region', { name: 'Fleet summary' });
    await within(strip).findByText('Online');
    expect(kpi(strip, 'Online').textContent).toContain('4of 5');
    expect(kpi(strip, 'Moving').textContent).toContain('2of 5');
    expect(kpi(strip, 'Charging').textContent).toContain('1of 5');
    expect(kpi(strip, 'In error or E-stopped').textContent).toContain('0of 5');
    // (87.4 * 3 + 12) / 4 = 68.55 -> 69 %
    expect(kpi(strip, 'Average battery').textContent).toContain('69%4 of 5 reporting');
    expect(kpi(strip, 'Possibly stale').textContent).toContain('1of 5');
    expect(kpi(strip, 'Possibly stale').textContent).toContain('1 with no data');
    // It re-renders every second: it must never be announced.
    expect(strip.closest('[aria-live]')).toBeNull();
    expect(strip.querySelector('[aria-live]')).toBeNull();
  });

  it('flags the lowest battery robot and selects it on click', async () => {
    await renderLoggedIn(backend());
    const strip = await screen.findByRole('region', { name: 'Fleet summary' });
    // The strip is shown before the first snapshot arrives: wait for the KPI itself.
    await within(strip).findByText('Lowest battery', { selector: 'dt' });
    const lowest = kpi(strip, 'Lowest battery');
    await within(lowest).findByText('12');
    expect(lowest.className).toContain('kpi--alert');
    fireEvent.click(
      within(lowest).getByRole('button', { name: 'Robot 2: select rbt-sim-amr-0002' }),
    );
    screen.getByRole('region', { name: 'rbt-sim-amr-0002' });
  });

  it('marks the live feed state next to the snapshot age', async () => {
    await renderLoggedIn(backend());
    const freshness = screen.getByLabelText('Data freshness');
    await within(freshness).findByText('Live');
    expect(within(freshness).getByText('Live').className).toBe('feed feed--ok');
  });
});

describe('no telemetry', () => {
  const NO_TELEMETRY = /No robot is sending data/;

  /** Logs in; every poll gets the current answer, which `answerWith` changes. */
  async function openWith(snapshot: LiveSnapshot) {
    let answer = () => jsonResponse(200, snapshot);
    const fetchMock = await renderLoggedIn(
      backend((url) => (url === '/api/v1/robots/live' ? answer() : undefined)),
    );
    return {
      answerWith(next: () => Response) {
        answer = next;
      },
      polls: () => fetchMock.mock.calls.filter(([url]) => url === '/api/v1/robots/live').length,
    };
  }

  function findFeed(label: string) {
    return within(screen.getByLabelText('Data freshness')).findByText(label);
  }

  it.each(['STALE', 'OFFLINE'] as const)(
    'warns instead of showing Live when every robot is %s',
    async (connectivity) => {
      await openWith(snapshotWithConnectivity(connectivity));
      expect((await findFeed('No telemetry')).className).toBe('feed feed--warn');
      const banner = screen.getByText(NO_TELEMETRY);
      expect(banner.closest('[role="status"]')).not.toBeNull();
      expect(screen.queryByRole('alert')).toBeNull();
    },
  );

  it('stays Live while one robot is online among stale ones', async () => {
    const snapshot = snapshotWithConnectivity('STALE');
    const [first, ...others] = snapshot.items;
    if (first === undefined) {
      throw new Error('the fixture has no robot');
    }
    await openWith({ ...snapshot, items: [{ ...first, connectivity: 'ONLINE' }, ...others] });
    await findFeed('Live');
    expect(screen.queryByText(NO_TELEMETRY)).toBeNull();
  });

  it('does not warn before any robot has reported', async () => {
    const snapshot = snapshotFixture();
    await openWith({
      ...snapshot,
      items: snapshot.items.filter((robot) => robot.last_seen_at === null),
    });
    await findFeed('Live');
    expect(screen.queryByText(NO_TELEMETRY)).toBeNull();
  });

  it('gives way to the error banner when the request fails', async () => {
    const live = await openWith(snapshotWithConnectivity('STALE'));
    await screen.findByText(NO_TELEMETRY);
    live.answerWith(() => problem(503, 'Service Unavailable'));
    await findFeed('Not updating');
    expect(screen.getByRole('alert').textContent).toContain('Live state is unavailable');
    expect(screen.queryByText(NO_TELEMETRY)).toBeNull();
  });

  it('goes back to Live, without the banner, when a robot is online again', async () => {
    const live = await openWith(snapshotWithConnectivity('STALE'));
    await findFeed('No telemetry');
    live.answerWith(() => jsonResponse(200, snapshotFixture()));
    await findFeed('Live');
    expect(screen.queryByText(NO_TELEMETRY)).toBeNull();
  });

  it('is announced once: the next polls do not touch the live region', async () => {
    const stale = snapshotWithConnectivity('STALE');
    const live = await openWith(stale);
    const region = (await screen.findByText(NO_TELEMETRY)).closest('[role="status"]');
    if (region === null) {
      throw new Error('the banner is not in a live region');
    }
    const onChange = vi.fn();
    const observer = new MutationObserver(onChange);
    observer.observe(region, {
      childList: true,
      characterData: true,
      attributes: true,
      subtree: true,
    });
    live.answerWith(() =>
      jsonResponse(200, {
        ...stale,
        items: stale.items.map((robot) => ({ ...robot, battery_percentage: 42 })),
      }),
    );
    const pollsBefore = live.polls();
    await waitFor(() => {
      expect(live.polls()).toBeGreaterThan(pollsBefore + 1);
    });
    expect(screen.getAllByText(/42/).length).toBeGreaterThan(0);
    expect(onChange).not.toHaveBeenCalled();
    observer.disconnect();
  });
});

describe('floor view toggle (2D / 3D)', () => {
  it('shows the 3D view by default when WebGL is available, with 3D pressed', async () => {
    await renderLoggedIn(backend());
    const scene = await screen.findByTestId('warehouse-3d');
    within(scene).getByText('5 robots in 3D');
    const view = toggle();
    expect(within(view).getByRole('button', { name: '3D view' }).getAttribute('aria-pressed')).toBe(
      'true',
    );
    expect(within(view).getByRole('button', { name: '2D map' }).getAttribute('aria-pressed')).toBe(
      'false',
    );
    expect(screen.queryByRole('group', { name: /Warehouse floor map/ })).toBeNull();
  });

  it('switches to the 2D map and back to the lazily loaded 3D view', async () => {
    await renderLoggedIn(backend());
    await show2DMap();
    expect(screen.queryByTestId('warehouse-3d')).toBeNull();
    fireEvent.click(within(toggle()).getByRole('button', { name: '3D view' }));

    const scene = await screen.findByTestId('warehouse-3d');
    within(scene).getByText('5 robots in 3D');
    expect(
      within(toggle()).getByRole('button', { name: '3D view' }).getAttribute('aria-pressed'),
    ).toBe('true');
    expect(screen.queryByRole('group', { name: /Warehouse floor map/ })).toBeNull();
    // The fleet table stays: it is the accessible way to read and select robots.
    screen.getByRole('table', { name: 'Fleet' });

    fireEvent.click(within(toggle()).getByRole('button', { name: '2D map' }));
    await screen.findByRole('group', { name: /Warehouse floor map/ });
    expect(screen.queryByTestId('warehouse-3d')).toBeNull();
  });

  it('shares the selection: a robot picked in 3D opens its detail and stays selected in 2D', async () => {
    await renderLoggedIn(backend());
    fireEvent.click(await screen.findByRole('button', { name: 'Pick robot 4 in 3D' }));
    screen.getByRole('region', { name: 'rbt-sim-amr-0004' });

    fireEvent.click(within(toggle()).getByRole('button', { name: '2D map' }));
    const map = await screen.findByRole('group', { name: /Warehouse floor map/ });
    const fourth = within(map).getByRole('button', { name: /rbt-sim-amr-0004/ });
    expect(fourth.getAttribute('aria-pressed')).toBe('true');
  });

  it('opens on the 2D map without WebGL, and keeps it usable if 3D is asked for', async () => {
    vi.mocked(hasWebGL).mockReturnValue(false);
    await renderLoggedIn(backend());
    await screen.findByRole('group', { name: /Warehouse floor map/ });
    expect(
      within(toggle()).getByRole('button', { name: '2D map' }).getAttribute('aria-pressed'),
    ).toBe('true');
    expect(screen.queryByText(/needs WebGL/)).toBeNull();
    fireEvent.click(within(toggle()).getByRole('button', { name: '3D view' }));

    expect(screen.getByText(/needs WebGL/).closest('[role="status"]')).not.toBeNull();
    expect(screen.queryByTestId('warehouse-3d')).toBeNull();
    const map = screen.getByRole('group', { name: /Warehouse floor map/ });
    fireEvent.click(within(map).getByRole('button', { name: /rbt-sim-amr-0001/ }));
    screen.getByRole('region', { name: 'rbt-sim-amr-0001' });
  });
});
