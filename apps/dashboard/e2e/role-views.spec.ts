import { fileURLToPath } from 'node:url';

import { expect, test, type Page } from '@playwright/test';

/**
 * Role views against the running stack (same prerequisites as smoke.spec.ts), logged in as ADMIN,
 * which sees every tab. It visits each tab and checks its main content. It never submits the
 * registration form: the registry is persistent and has no delete, so a test robot would stay.
 *
 * With E2E_SCREENSHOTS=1 it also writes the README screenshots (light theme, 1440 x 900) to
 * docs/assets/view-*.png, overwriting the committed ones.
 */
const email = process.env.E2E_ADMIN_EMAIL ?? '';
const password = process.env.E2E_ADMIN_PASSWORD ?? '';
const screenshots = process.env.E2E_SCREENSHOTS === '1';

test.skip(
  email === '' || password === '',
  'Set E2E_ADMIN_EMAIL and E2E_ADMIN_PASSWORD (needs the stack)',
);

function asset(name: string): string {
  return fileURLToPath(new URL(`../../../docs/assets/${name}`, import.meta.url));
}

async function capture(page: Page, name: string) {
  if (screenshots) {
    await page.screenshot({ path: asset(name) });
  }
}

test('admin visits every view tab without changing anything', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();

  const tabs = page.getByRole('tablist', { name: 'Views' }).getByRole('tab');
  await expect(tabs).toHaveText([
    'Overview',
    'Operations',
    'Maintenance',
    'Diagnostics',
    'Registry',
  ]);
  await expect(page.getByRole('tab', { name: 'Overview' })).toHaveAttribute(
    'aria-selected',
    'true',
  );
  await expect(page.getByRole('table', { name: 'Fleet' }).locator('tbody tr')).toHaveCount(5);

  // Operations: robots by activity, the large 2D map, and the controls once a robot is chosen.
  await page.getByRole('tab', { name: 'Operations' }).click();
  const activity = page.getByRole('table', { name: 'Robots by activity' });
  await expect(activity.locator('tbody tr[data-robot-id]')).toHaveCount(5);
  await expect(
    page.getByRole('tabpanel').getByRole('group', { name: /Warehouse floor map/ }),
  ).toBeVisible();
  await page.getByRole('button', { name: 'R1, rbt-sim-amr-0001' }).click();
  await expect(page.getByRole('button', { name: 'Emergency stop Robot 1' })).toBeVisible();

  // Maintenance: the watchlist (possibly empty) and one battery bar per robot.
  await page.getByRole('tab', { name: 'Maintenance' }).click();
  await expect(page.getByRole('heading', { name: /Health watchlist/ })).toBeVisible();
  await expect(
    page.getByRole('list', { name: 'Battery by robot' }).getByRole('listitem'),
  ).toHaveCount(5);
  await capture(page, 'view-maintenance.png');

  // Diagnostics: pick a robot, wait for its telemetry, registry record and raw JSON.
  await page.getByRole('tab', { name: 'Diagnostics' }).click();
  await page.getByRole('button', { name: /rbt-sim-amr-0002/ }).click();
  await expect(page.getByRole('heading', { name: 'Telemetry of rbt-sim-amr-0002' })).toBeVisible();
  await expect(page.locator('pre.raw')).toContainText('"robot_id": "rbt-sim-amr-0002"');
  await expect(page.getByRole('region', { name: 'Registry record' })).toContainText('SIM-AMR-0002');
  await capture(page, 'view-diagnostics.png');

  // Registry: the list and the form, which is not submitted.
  await page.getByRole('tab', { name: 'Registry' }).click();
  const registry = page.getByRole('table', { name: 'Registered robots' });
  await expect(registry.locator('tbody tr')).not.toHaveCount(0);
  await expect(registry).toContainText('rbt-sim-amr-0001');
  await expect(page.getByRole('button', { name: 'Register robot' })).toBeVisible();
  await capture(page, 'view-registry.png');
});
