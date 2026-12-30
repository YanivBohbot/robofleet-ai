import { fileURLToPath } from 'node:url';

import { expect, test, type Page } from '@playwright/test';

/**
 * Missions and the emergency stop against the running stack (same prerequisites as smoke.spec.ts,
 * with a simulator that listens to commands). It moves and stops the simulated Robot 1, then leaves
 * it on its patrol. Robot 1 must be online, charged and not on a mission when the test starts.
 *
 * With E2E_SCREENSHOTS=1 it also writes the README screenshot docs/assets/view-operations.png.
 */
const email = process.env.E2E_ADMIN_EMAIL ?? '';
const password = process.env.E2E_ADMIN_PASSWORD ?? '';

test.skip(
  email === '' || password === '',
  'Set E2E_ADMIN_EMAIL and E2E_ADMIN_PASSWORD (needs the stack)',
);

/** The robot answers within 2 s, then the live state follows with the next telemetry and poll. */
const ANSWER = { timeout: 10_000 };

const robotPanel = (page: Page) => page.getByRole('region', { name: 'Robot 1', exact: true });
const missionPanel = (page: Page) => page.getByRole('region', { name: 'Mission of Robot 1' });
const lastMission = (page: Page) =>
  page.getByRole('list', { name: 'Last missions' }).getByRole('listitem').first();

async function resetStop(page: Page) {
  await page.getByRole('button', { name: 'Reset the emergency stop' }).click(ANSWER);
  await page.getByRole('button', { name: 'Yes, reset Robot 1' }).click();
  await expect(page.getByText(/^Robot 1 confirmed the reset at/)).toBeVisible(ANSWER);
}

test('sends robot 1 to point C, stops it, resets it, and cancels a second mission', async ({
  page,
}) => {
  test.setTimeout(90_000);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();
  await page.getByRole('tab', { name: 'Operations' }).click();
  await page.getByRole('button', { name: 'R1, rbt-sim-amr-0001' }).click();

  // First mission, from the buttons.
  await page.getByRole('button', { name: 'Send to a point' }).click();
  await page.getByRole('button', { name: 'Point C (30.0, 20.0)' }).click();
  await page.getByRole('button', { name: 'Send R1 to (30.0, 20.0)' }).click();
  await expect(missionPanel(page).getByText('On its way')).toBeVisible(ANSWER);
  await expect(robotPanel(page).getByText('On mission')).toBeVisible(ANSWER);
  await expect(missionPanel(page).getByText(/^\d+\s%$/)).toBeVisible(ANSWER);
  if (process.env.E2E_SCREENSHOTS === '1') {
    await page.screenshot({
      path: fileURLToPath(new URL('../../../docs/assets/view-operations.png', import.meta.url)),
    });
  }

  let isStopped = false;
  try {
    isStopped = true;
    await page.getByRole('button', { name: 'Emergency stop Robot 1' }).click();
    await expect(page.getByText(/^Robot 1 confirmed the stop at/)).toBeVisible(ANSWER);
    // The label of EMERGENCY_STOPPED, which comes from the telemetry and not from the button.
    await expect(robotPanel(page).getByText('E-stopped', { exact: true })).toBeVisible(ANSWER);
    await expect(lastMission(page)).toContainText('Stopped by an emergency stop.', ANSWER);

    await resetStop(page);
    isStopped = false;
    await expect(robotPanel(page).getByText('E-stopped', { exact: true })).toBeHidden(ANSWER);
  } finally {
    // A failed run must not leave the robot stopped for the next test.
    if (isStopped) {
      await resetStop(page).catch(() => undefined);
    }
  }

  // Second mission, from a click on the map, in the south-east corner: far from every patrol, so
  // the robot cannot arrive before the cancel.
  await page.getByRole('button', { name: 'Send to a point' }).click();
  const floor = page.getByTestId('choose-point');
  const box = await floor.boundingBox();
  if (box === null) {
    throw new Error('the floor map is not displayed');
  }
  await floor.click({ position: { x: (38 / 40) * box.width, y: ((25 - 2) / 25) * box.height } });
  await page.getByRole('button', { name: /^Send R1 to \((37\.9|38\.\d), (1\.9|2\.\d)\)$/ }).click();
  await expect(missionPanel(page).getByText('On its way')).toBeVisible(ANSWER);
  await page.getByRole('button', { name: 'Cancel mission' }).click();
  await expect(lastMission(page)).toContainText('Cancelled', ANSWER);
  await expect(page.getByRole('button', { name: 'Send to a point' })).toBeVisible(ANSWER);
});
