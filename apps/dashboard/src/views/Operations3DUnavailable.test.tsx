import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import { advance } from '../test/driving';
import {
  STOP_1,
  button,
  driveStatus,
  drivingRoutes,
  keyDown,
  openAndTakeControl,
} from '../test/drivingApp';

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: () => true }));
vi.mock('../fleet3d/Warehouse3D', () => {
  throw new Error('Failed to fetch dynamically imported module');
});

afterEach(() => {
  vi.useRealTimers();
});

it('keeps the driving and the stop when the 3D view cannot be downloaded', async () => {
  vi.spyOn(console, 'error').mockImplementation(() => undefined); // React logs the caught error.
  const app = await openAndTakeControl(drivingRoutes());
  fireEvent.click(button('3D view'));
  await act(() => vi.dynamicImportSettled());
  await advance(0);
  screen.getByText('The 3D view could not start. Showing the 2D map.');
  screen.getByRole('group', { name: /Warehouse floor map/ });

  keyDown('ArrowUp');
  await advance(300);
  expect(driveStatus()).toContain('Driving');
  expect(app.lastOrder()?.linear_mps).toBe(0.6);
  fireEvent.click(button('Emergency stop Robot 1'));
  await advance(0);
  expect(app.requests(STOP_1)).toHaveLength(1);
});
