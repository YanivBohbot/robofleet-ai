import { act, fireEvent, screen, within } from '@testing-library/react';
import type { ReactElement } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import '../fleet3d/Warehouse3D';
import { advance } from '../test/driving';
import {
  DRIVE_1,
  STOP_1,
  button,
  clickTake,
  driveStatus,
  drivingRoutes,
  keyDown,
  openRobot1,
} from '../test/drivingApp';

/** The 3D view of Operations around its canvas. What is inside is in fleet3d/FollowScene.test.tsx. */

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: () => true }));
vi.mock('@react-three/drei', () => ({ useGLTF: { preload: () => undefined } }));
vi.mock('@react-three/fiber', () => ({
  Canvas: ({ children }: { children: ReactElement<{ onContextLost?: () => void }> }) => (
    <button
      type="button"
      onClick={() => {
        children.props.onContextLost?.();
      }}
    >
      Lose the graphics context
    </button>
  ),
}));

afterEach(() => {
  vi.useRealTimers();
});

async function show3D() {
  fireEvent.click(button('3D view'));
  await act(() => vi.dynamicImportSettled());
  screen.getByTestId('warehouse-3d');
}

function followButton() {
  return screen.queryByRole('button', { name: /^Follow/ });
}

function isFollowing(): boolean {
  return button('Follow Robot 1').getAttribute('aria-pressed') === 'true';
}

describe('2D and 3D', () => {
  it('opens on the 2D map, without the follow button', async () => {
    await openRobot1(drivingRoutes());
    screen.getByRole('group', { name: /Warehouse floor map/ });
    expect(button('2D map').getAttribute('aria-pressed')).toBe('true');
    expect(followButton()).toBeNull();

    await show3D();
    expect(isFollowing()).toBe(false);
    fireEvent.click(button('2D map'));
    screen.getByRole('group', { name: /Warehouse floor map/ });
    expect(followButton()).toBeNull();
  });

  it('has no follow button in the Overview', async () => {
    await openRobot1(drivingRoutes());
    fireEvent.click(screen.getByRole('tab', { name: 'Overview' }));
    await act(() => vi.dynamicImportSettled());
    screen.getByTestId('warehouse-3d');
    button('Reset view');
    expect(followButton()).toBeNull();
  });

  it('says in 3D that the floor is clicked in 2D, and still takes the named points', async () => {
    await openRobot1(drivingRoutes());
    fireEvent.click(button('Send to a point'));
    screen.getByText(/^Click where R1 must go/);
    await show3D();
    screen.getByText(/^Choose A to E or x and y for R1. Clicks on the floor work in 2D only/);
    fireEvent.click(button('Point C (30.0, 20.0)'));
    button('Send R1 to (30.0, 20.0)');
    // The chosen point is shown in the scene too.
    within(screen.getByTestId('warehouse-3d')).getByText('Not sent yet');
  });
});

describe('the follow camera', () => {
  it('follows when control is taken in 3D, until the operator turns it off', async () => {
    const app = await openRobot1(drivingRoutes());
    await show3D();
    clickTake();
    await advance(200);
    expect(isFollowing()).toBe(true);

    fireEvent.click(button('Follow Robot 1'));
    expect(isFollowing()).toBe(false);
    // The next reports and polls do not turn it on again.
    await advance(2500);
    expect(isFollowing()).toBe(false);
    expect(driveStatus()).toContain('Standing still');
    expect(app.orders().length).toBeGreaterThan(20);
  });

  it('is turned off by "Reset view" and by another robot', async () => {
    await openRobot1(drivingRoutes());
    await show3D();
    fireEvent.click(button('Follow Robot 1'));
    expect(isFollowing()).toBe(true);
    fireEvent.click(button('Reset view'));
    expect(isFollowing()).toBe(false);

    fireEvent.click(button('Follow Robot 1'));
    fireEvent.click(button('R3, rbt-sim-amr-0003'));
    expect(button('Follow Robot 3').getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(button('R1, rbt-sim-amr-0001'));
    expect(isFollowing()).toBe(false);
  });
});

it('goes on driving on the 2D map when the graphics context is lost', async () => {
  const app = await openRobot1(drivingRoutes());
  await show3D();
  clickTake();
  await advance(200);
  // fireEvent does not move the focus: this is the browser's event, not a click of the operator.
  keyDown('ArrowUp');
  fireEvent.click(button('Lose the graphics context'));
  screen.getByText('The 3D view stopped working. Showing the 2D map.');
  screen.getByRole('group', { name: /Warehouse floor map/ });

  await advance(500);
  expect(app.lastOrder()?.linear_mps).toBe(0.6);
  fireEvent.click(button('Emergency stop Robot 1'));
  await advance(0);
  expect(app.requests(STOP_1)).toHaveLength(1);
  const sent = app.requests(DRIVE_1).length;
  await advance(500);
  expect(app.requests(DRIVE_1)).toHaveLength(sent);

  // The operator can try 3D again.
  await show3D();
  expect(screen.queryByText(/The 3D view stopped working/)).toBeNull();
});
