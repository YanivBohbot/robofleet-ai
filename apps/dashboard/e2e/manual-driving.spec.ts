import { expect, test, type Page } from '@playwright/test';

/**
 * Manual driving against the running stack (ADR-0027, same prerequisites as missions.spec.ts). It
 * drives and stops the simulated Robot 1, then leaves it on its patrol. Robot 1 must be online,
 * charged, not on a mission and not driven by another ADMIN when the test starts.
 */
const email = process.env.E2E_ADMIN_EMAIL ?? '';
const password = process.env.E2E_ADMIN_PASSWORD ?? '';

test.skip(
  email === '' || password === '',
  'Set E2E_ADMIN_EMAIL and E2E_ADMIN_PASSWORD (needs the stack)',
);

/** The robot answers within 2 s, then the live state follows with the next telemetry and poll. */
const ANSWER = { timeout: 10_000 };

const drivePanel = (page: Page) => page.getByRole('region', { name: 'Drive Robot 1' });
const driveControls = (page: Page) =>
  page.getByRole('group', { name: 'Drive controls of Robot 1' });
const driveStatus = (page: Page) => drivePanel(page).getByRole('status');

/** Where the map draws Robot 1, in SVG units (20 per metre). */
async function markerPosition(page: Page): Promise<{ x: number; y: number }> {
  const body = page.locator('[data-robot-id="rbt-sim-amr-0001"] .robot__body');
  return {
    x: Number(await body.getAttribute('cx')),
    y: Number(await body.getAttribute('cy')),
  };
}

async function distanceFrom(page: Page, start: { x: number; y: number }): Promise<number> {
  const now = await markerPosition(page);
  return Math.hypot(now.x - start.x, now.y - start.y);
}

async function takeControl(page: Page) {
  await drivePanel(page).getByRole('button', { name: 'Take control' }).click();
  await expect(driveStatus(page)).toContainText('You have control of Robot 1', ANSWER);
  await expect(driveStatus(page)).toContainText('Standing still', ANSWER);
  await expect(driveControls(page)).toBeFocused();
}

async function resetStop(page: Page) {
  await page.getByRole('button', { name: 'Reset the emergency stop' }).click(ANSWER);
  await page.getByRole('button', { name: 'Yes, reset Robot 1' }).click();
  await expect(page.getByText(/^Robot 1 confirmed the reset at/)).toBeVisible(ANSWER);
}

test('drives robot 1 by hand, stops it while driving, takes it again and releases it', async ({
  page,
}) => {
  test.setTimeout(90_000);
  await page.setViewportSize({ width: 1366, height: 768 });
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();
  await page.getByRole('tab', { name: 'Operations' }).click();
  await page.getByRole('button', { name: 'R1, rbt-sim-amr-0001' }).click();

  await takeControl(page);
  // The stop and the drive controls are on screen together.
  await expect(page.getByRole('button', { name: 'Emergency stop Robot 1' })).toBeInViewport({
    ratio: 1,
  });
  await expect(driveControls(page)).toBeInViewport({ ratio: 1 });

  // Hold the arrow: the robot moves on the map, by more than 0.5 m (10 SVG units).
  const start = await markerPosition(page);
  await page.keyboard.down('ArrowUp');
  await expect(driveStatus(page)).toContainText('Driving', ANSWER);
  await expect.poll(() => distanceFrom(page, start), ANSWER).toBeGreaterThan(10);
  await page.keyboard.up('ArrowUp');
  await expect(driveStatus(page)).toContainText('Standing still', ANSWER);
  const stillAt = await markerPosition(page);
  await page.waitForTimeout(1_000);
  expect(await distanceFrom(page, stillAt)).toBeLessThan(1);

  let isStopped = false;
  try {
    // The emergency stop while a key is held.
    await page.keyboard.down('ArrowLeft');
    await expect(driveStatus(page)).toContainText('Driving', ANSWER);
    isStopped = true;
    await page.getByRole('button', { name: 'Emergency stop Robot 1' }).click();
    await expect(page.getByText(/^Robot 1 confirmed the stop at/)).toBeVisible(ANSWER);
    await expect(driveStatus(page)).toContainText('Your driving of Robot 1 ended');
    await expect(driveControls(page)).toBeHidden();
    await page.keyboard.up('ArrowLeft');

    await resetStop(page);
    isStopped = false;
  } finally {
    // A failed run must not leave the robot stopped for the next test.
    if (isStopped) {
      await resetStop(page).catch(() => undefined);
    }
  }

  // Again, with a hold button this time.
  await takeControl(page);
  const again = await markerPosition(page);
  await page.getByRole('button', { name: 'Back', exact: true }).hover();
  await page.mouse.down();
  await expect.poll(() => distanceFrom(page, again), ANSWER).toBeGreaterThan(10);
  await page.mouse.up();
  await expect(driveStatus(page)).toContainText('Standing still', ANSWER);

  await page.getByRole('button', { name: 'Release control' }).click();
  await expect(driveStatus(page)).toContainText('You released Robot 1', ANSWER);
});
