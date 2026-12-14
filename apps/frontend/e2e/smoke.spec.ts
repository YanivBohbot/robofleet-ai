import { expect, test } from '@playwright/test';

/**
 * MVP smoke test against the running stack: infra, backend on 127.0.0.1:3000, telemetry worker
 * and the warehouse-1 simulator publishing to Kafka. Credentials come from the environment only.
 */
const email = process.env.E2E_EMAIL ?? '';
const password = process.env.E2E_PASSWORD ?? '';

test.skip(email === '' || password === '', 'Set E2E_EMAIL and E2E_PASSWORD (needs the stack)');

test('logs in and sees the 5 simulated robots update', async ({ page }) => {
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();

  const table = page.getByRole('table', { name: 'Fleet' });
  await expect(table.locator('tbody tr')).toHaveCount(5);

  // The 3D view is the default when WebGL is available: switch to the 2D map, whose markers are
  // DOM buttons that can be counted.
  await page
    .getByRole('group', { name: 'Floor view' })
    .getByRole('button', { name: '2D map' })
    .click();
  const map = page.getByRole('group', { name: /Warehouse floor map/ });
  await expect(map.getByRole('button')).toHaveCount(5);

  // The simulator runs at real time and the page polls every second: something must change
  // (a pose, a battery value or a last-seen time) within 5 s.
  const before = await table.locator('tbody').innerText();
  await expect
    .poll(async () => table.locator('tbody').innerText(), { timeout: 5_000, intervals: [500] })
    .not.toBe(before);
});
