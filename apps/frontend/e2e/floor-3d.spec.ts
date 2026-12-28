import { fileURLToPath } from 'node:url';

import { expect, test, type Locator, type Page } from '@playwright/test';

/**
 * 3D floor view against the running stack (same prerequisites as smoke.spec.ts). It switches to
 * 3D, checks that WebGL drew a real frame, selects a robot by clicking it in the scene, and saves
 * the README screenshot (docs/assets/dashboard-3d.png, 1440 x 1000, light theme).
 */
const email = process.env.E2E_EMAIL ?? '';
const password = process.env.E2E_PASSWORD ?? '';

test.skip(email === '' || password === '', 'Set E2E_EMAIL and E2E_PASSWORD (needs the stack)');

const SCREENSHOT = fileURLToPath(new URL('../../../docs/assets/dashboard-3d.png', import.meta.url));

/** Distinct colours in the canvas pixels (sampled), decoded in the page: no image library. */
async function distinctColours(page: Page, canvas: Locator): Promise<number> {
  // Hide the DOM overlays (labels, Reset view) so only WebGL pixels are counted.
  const hide = await page.addStyleTag({
    content: '.scene__labels, .scene__reset { visibility: hidden !important; }',
  });
  const png = await canvas.screenshot();
  await hide.evaluate((node) => {
    node.parentNode?.removeChild(node);
  });
  return page.evaluate(async (base64) => {
    const image = new Image();
    image.src = `data:image/png;base64,${base64}`;
    await image.decode();
    const sheet = document.createElement('canvas');
    sheet.width = image.width;
    sheet.height = image.height;
    const context = sheet.getContext('2d');
    if (context === null) {
      return 0;
    }
    context.drawImage(image, 0, 0);
    const { data } = context.getImageData(0, 0, sheet.width, sheet.height);
    const colours = new Set<number>();
    for (let i = 0; i + 2 < data.length; i += 4 * 5) {
      colours.add(((data[i] ?? 0) << 16) | ((data[i + 1] ?? 0) << 8) | (data[i + 2] ?? 0));
    }
    return colours.size;
  }, png.toString('base64'));
}

test('opens on the 3D view, renders the floor and selects a robot in the scene', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  // Light theme for the screenshot; reduced motion so robots snap to their pose (no glide) and
  // the click lands where the label is.
  await page.emulateMedia({ colorScheme: 'light', reducedMotion: 'reduce' });
  await page.goto('/');
  await page.getByLabel('Email').fill(email);
  await page.getByLabel('Password').fill(password);
  await page.getByRole('button', { name: 'Log in' }).click();
  await expect(page.getByRole('table', { name: 'Fleet' }).locator('tbody tr')).toHaveCount(5);

  // 3D is the default view when WebGL is available (headless Chromium has software WebGL).
  const toggle = page.getByRole('group', { name: 'Floor view' });
  await expect(toggle.getByRole('button', { name: '3D view' })).toHaveAttribute(
    'aria-pressed',
    'true',
  );

  const scene = page.getByRole('img', { name: /3D view of the warehouse floor/ });
  const canvas = scene.locator('canvas');
  await expect(canvas).toBeVisible();
  // The click below uses page coordinates: the whole floor must be on screen.
  await canvas.scrollIntoViewIfNeeded();
  const labels = scene.locator('[data-robot-label]');
  await expect(labels).toHaveCount(5);

  // At least one real frame: a blank canvas has 1 colour; floor, grid, tape, shading and robots
  // give many.
  await expect
    .poll(async () => distinctColours(page, canvas), { timeout: 10_000 })
    .toBeGreaterThan(20);

  // Click the robot whose label is farthest from the others (labels never take pointer events,
  // so the click reaches the robot's hit cylinder just under its label).
  const boxes = await labels.evaluateAll((nodes) =>
    nodes.map((node) => {
      const rect = node.getBoundingClientRect();
      return {
        id: node.getAttribute('data-robot-label') ?? '',
        x: rect.x + rect.width / 2,
        y: rect.y + rect.height / 2,
      };
    }),
  );
  const isolated = boxes
    .map((box) => ({
      ...box,
      gap: Math.min(
        ...boxes.filter((other) => other !== box).map((o) => Math.hypot(o.x - box.x, o.y - box.y)),
      ),
    }))
    .sort((a, b) => b.gap - a.gap)[0];
  expect(isolated).toBeDefined();
  if (isolated === undefined) {
    return;
  }
  await page.mouse.click(isolated.x, isolated.y + 6);
  await expect(page.getByRole('region', { name: isolated.id })).toBeVisible();
  await expect(scene.locator(`[data-robot-label="${isolated.id}"]`)).toHaveClass(/is-selected/);

  // Settle, move the pointer off the scene, then save the README screenshot.
  await page.mouse.move(5, 5);
  await page.waitForTimeout(600);
  await page.screenshot({ path: SCREENSHOT });
});
