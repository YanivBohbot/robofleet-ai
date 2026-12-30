import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { LiveSnapshot } from '../api/types';
import { LOGIN_OK, jsonResponse, snapshotFixture } from '../test/fixtures';
import { backend, renderLoggedIn } from '../test/renderApp';
import { initials } from '../app/Dashboard';

// jsdom has no WebGL: the overview opens on the 2D map, and the 3D chunk is never loaded.
vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

type Override = Parameters<typeof backend>[0];

function backendAs(role: string, extra: Override = null) {
  return backend((url, init) => {
    if (url === '/api/v1/auth/login') {
      return jsonResponse(200, { ...LOGIN_OK, role });
    }
    return extra?.(url, init);
  });
}

/** Every robot online, moving and healthy: nothing on the watchlist. */
function healthySnapshot(): LiveSnapshot {
  const snapshot = snapshotFixture();
  return {
    ...snapshot,
    items: snapshot.items.map((robot) => ({
      ...robot,
      connectivity: 'ONLINE',
      operational_status: 'MOVING',
      pose: { frame_id: 'map', x_m: 5, y_m: 5, yaw_rad: 0 },
      battery_percentage: 80,
      charging: false,
      temperature_c: 30,
      last_seen_at: '2026-01-01T08:02:10.000Z',
    })),
  };
}

function rows(): HTMLElement[] {
  const table = screen.getByRole('table', { name: 'Fleet' });
  return within(table).getAllByRole('row').slice(1);
}

describe('fleet summary', () => {
  it('shows the hero numbers and an illustration that is decoration only', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    const summary = await screen.findByRole('region', { name: 'Fleet summary' });
    await within(summary).findByText('Online', { selector: 'dt' });
    within(summary).getByRole('heading', { name: 'Fleet overview' });
    const art = summary.querySelector('svg.hero__art');
    expect(art?.getAttribute('aria-hidden')).toBe('true');
    expect(summary.querySelector('img')).toBeNull();
    // A constant snapshot: no change since login, so no delta badge at all.
    expect(within(summary).queryByText(/since login/)).toBeNull();
  });

  it('shows a delta only once the polled numbers really change', async () => {
    let polls = 0;
    await renderLoggedIn(
      backendAs('OBSERVER', (url) => {
        if (url !== '/api/v1/robots/live') {
          return undefined;
        }
        polls += 1;
        const snapshot = snapshotFixture();
        if (polls > 1) {
          // Robot 0003 starts moving: Moving goes from 2 to 3.
          snapshot.items = snapshot.items.map((robot) =>
            robot.robot_id === 'rbt-sim-amr-0003'
              ? { ...robot, operational_status: 'MOVING' }
              : robot,
          );
        }
        return jsonResponse(200, snapshot);
      }),
    );
    const summary = await screen.findByRole('region', { name: 'Fleet summary' });
    const moving = (await within(summary).findByText('Moving', { selector: 'dt' }))
      .parentElement as HTMLElement;
    await waitFor(
      () => {
        expect(moving.textContent).toContain('3of 5');
      },
      { timeout: 3000 },
    );
    within(moving).getByText('+1 since login');
  });
});

describe('important alerts', () => {
  it('lists the watchlist worst first, with ids as text and the severity in words', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    const card = await screen.findByRole('region', { name: /Important alerts/ });
    const items = await within(card).findAllByRole('listitem');
    expect(items.map((item) => item.querySelector('.alert-item__robot')?.textContent)).toEqual([
      'rbt-sim-amr-0002',
      'rbt-sim-amr-0003',
      'rbt-sim-amr-0005',
    ]);
    const [first, , third] = items;
    if (first === undefined || third === undefined) {
      throw new Error('expected three alerts');
    }
    within(third).getByText('No live data: the robot never reported.');
    expect(within(first).getByText('Warning').className).toBe('visually-hidden');
    // The observer has no Maintenance view, so no Details button.
    expect(within(card).queryByRole('button')).toBeNull();
  });

  it('says all robots operate normally when nothing crosses a threshold', async () => {
    await renderLoggedIn(
      backendAs('OBSERVER', (url) =>
        url === '/api/v1/robots/live' ? jsonResponse(200, healthySnapshot()) : undefined,
      ),
    );
    const card = await screen.findByRole('region', { name: /Important alerts/ });
    await within(card).findByText('All robots operating normally');
    expect(within(card).queryByRole('list')).toBeNull();
  });

  it('opens the Maintenance view from Details, and moves the focus to its tab', async () => {
    await renderLoggedIn(backendAs('ADMIN'));
    const card = await screen.findByRole('region', { name: /Important alerts/ });
    fireEvent.click(within(card).getByRole('button', { name: 'Details in the Maintenance view' }));
    const tab = screen.getByRole('tab', { name: 'Maintenance' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(tab);
    // The watchlist needs the first live snapshot, which may not have arrived yet.
    await screen.findByRole('heading', { name: /Health watchlist/ });
  });
});

describe('fleet table filters and details', () => {
  it('filters the rows client-side and counts each filter', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    await screen.findByRole('table', { name: 'Fleet' });
    const filters = screen.getByRole('group', { name: 'Filter robots' });
    const pill = (name: RegExp) => within(filters).getByRole('button', { name });
    expect(pill(/^All/).getAttribute('aria-pressed')).toBe('true');
    expect(rows()).toHaveLength(5);

    fireEvent.click(pill(/^Charging/));
    expect(pill(/^Charging/).getAttribute('aria-pressed')).toBe('true');
    expect(rows().map((row) => row.getAttribute('data-robot-id'))).toEqual(['rbt-sim-amr-0002']);

    fireEvent.click(pill(/^Attention/));
    expect(pill(/^Attention/).textContent).toBe('Attention3');
    expect(rows()).toHaveLength(3);

    fireEvent.click(pill(/^Moving/));
    expect(rows().map((row) => row.getAttribute('data-robot-id'))).toEqual([
      'rbt-sim-amr-0001',
      'rbt-sim-amr-0004',
    ]);
  });

  it('Details opens Diagnostics on that robot for a role that has it', async () => {
    await renderLoggedIn(backendAs('ADMIN'));
    await screen.findByRole('table', { name: 'Fleet' });
    fireEvent.click(screen.getByRole('button', { name: 'Details of rbt-sim-amr-0003' }));
    const tab = screen.getByRole('tab', { name: 'Diagnostics' });
    expect(tab.getAttribute('aria-selected')).toBe('true');
    expect(document.activeElement).toBe(tab);
    const picked = screen.getByRole('button', { name: /rbt-sim-amr-0003/ });
    expect(picked.getAttribute('aria-pressed')).toBe('true');
  });

  it('Details selects the robot for a role without Diagnostics', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    await screen.findByRole('table', { name: 'Fleet' });
    fireEvent.click(screen.getByRole('button', { name: 'Details of rbt-sim-amr-0004' }));
    screen.getByRole('region', { name: 'rbt-sim-amr-0004' });
    expect(screen.queryByRole('tablist')).toBeNull();
  });
});

describe('battery chart', () => {
  it('waits for two polls, then shows the session line with range pills', async () => {
    await renderLoggedIn(backendAs('OBSERVER'));
    const card = await screen.findByRole('region', { name: 'Average battery' });
    within(card).getByText(/since you logged in/);
    const range = within(card).getByRole('group', { name: 'Chart range' });
    expect(
      within(range)
        .getAllByRole('button')
        .map((button) => [button.textContent, button.getAttribute('aria-pressed')]),
    ).toEqual([
      ['1 min', 'true'],
      ['5 min', 'false'],
      ['10 min', 'false'],
    ]);
    const average = ((87.4 * 3 + 12) / 4).toFixed(1);
    await within(card).findByText(average, {}, { timeout: 3000 });
    within(card).getByText('% now');
    expect(card.querySelector('path.chart__line')?.getAttribute('d')).toMatch(/^M/);
    within(card).getByText(`Last 1 min: low ${average} %, high ${average} %`);
    fireEvent.click(within(range).getByRole('button', { name: '5 min' }));
    within(card).getByText(`Last 5 min: low ${average} %, high ${average} %`);
  });
});

describe('initials', () => {
  it('takes two letters from the email local part', () => {
    expect(initials('observer@robofleet.local')).toBe('OB');
    expect(initials('maintenance.lead@robofleet.local')).toBe('ML');
    expect(initials('robotics_engineer@x')).toBe('RE');
    expect(initials('')).toBe('?');
  });
});
