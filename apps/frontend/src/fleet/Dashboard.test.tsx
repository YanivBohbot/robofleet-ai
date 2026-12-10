import { fireEvent, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { hasWebGL } from '../fleet3d/webgl';
import { LOGIN_OK, jsonResponse, problem } from '../test/fixtures';
import { backend, renderApp, renderLoggedIn, submitLogin } from '../test/renderApp';
import type { WarehouseMapProps } from './WarehouseMap';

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
    expect(screen.queryByRole('status')).toBeNull();
    fireEvent.click(within(toggle()).getByRole('button', { name: '3D view' }));

    const notice = screen.getByRole('status');
    expect(notice.textContent).toContain('needs WebGL');
    expect(screen.queryByTestId('warehouse-3d')).toBeNull();
    const map = screen.getByRole('group', { name: /Warehouse floor map/ });
    fireEvent.click(within(map).getByRole('button', { name: /rbt-sim-amr-0001/ }));
    screen.getByRole('region', { name: 'rbt-sim-amr-0001' });
  });
});
