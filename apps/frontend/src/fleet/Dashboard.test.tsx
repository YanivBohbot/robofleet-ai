import { fireEvent, screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { LOGIN_OK, jsonResponse, problem } from '../test/fixtures';
import { backend, renderApp, renderLoggedIn, submitLogin } from '../test/renderApp';

describe('dashboard', () => {
  it('draws every robot with a known pose on the map and selects one by click', async () => {
    await renderLoggedIn(backend());
    const map = await screen.findByRole('group', { name: /Warehouse floor map/ });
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
    const map = await screen.findByRole('group', { name: /Warehouse floor map/ });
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
