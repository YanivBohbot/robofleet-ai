import { QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, renderHook, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { createQueryClient } from '../App';
import { AuthProvider } from '../auth/AuthContext';
import { advance, hangUntilAborted } from '../test/driving';
import {
  DRIVE_1,
  RELEASE_1,
  ROBOT_1,
  STOP_1,
  TAKE_1,
  button,
  clickTake,
  drivePanel,
  driveStatus,
  drivingRoutes,
  heldBack,
  keyDown,
  moveFocusTo,
  openAndTakeControl,
  openRobot1,
  takenAnswer,
} from '../test/drivingApp';
import { jsonResponse, problem, stubFetch } from '../test/fixtures';
import { useManualDriving } from './useManualDriving';

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

const hang = (init: RequestInit | undefined) => hangUntilAborted<Response>(init?.signal);

afterEach(() => {
  vi.useRealTimers();
});

describe('emergency stop of the driven robot (rule 6)', () => {
  it('first ends the driving, then sends the stop, in the click itself', async () => {
    const routes = drivingRoutes({ [DRIVE_1]: hang });
    const { requests, orders } = await openAndTakeControl(routes);
    keyDown('ArrowUp');
    const pendingBefore = orders().filter(({ signal }) => signal?.aborted === false);
    expect(pendingBefore).toHaveLength(2);
    let pendingAtStop = -1;
    routes[STOP_1] = () => {
      pendingAtStop = orders().filter(({ signal }) => signal?.aborted === false).length;
      return jsonResponse(200, { command_id: 'c', robot_id: ROBOT_1, result: 'ACCEPTED' });
    };
    const count = orders().length;
    expect(button('Emergency stop Robot 1').disabled).toBe(false);
    fireEvent.click(button('Emergency stop Robot 1'));
    expect(orders().every(({ signal }) => signal?.aborted)).toBe(true);
    // Not a timer: only the promises settle.
    await advance(0);
    expect(requests(STOP_1)).toHaveLength(1);
    expect(pendingAtStop).toBe(0);
    await advance(2_000);
    expect(orders()).toHaveLength(count);
    expect(driveStatus()).toContain('Your driving of Robot 1 ended');
    expect(driveStatus()).toContain('You pressed the emergency stop.');
    expect(driveStatus()).not.toMatch(/has stopped|is stopped/);
  });

  it('does not end the driving when another robot is stopped', async () => {
    vi.useFakeTimers();
    const routes = drivingRoutes();
    const fetchMock = stubFetch((url, init) => routes[url]?.(init) ?? problem(404, 'Not Found'));
    const { result } = renderHook(() => useManualDriving(ROBOT_1), {
      wrapper: ({ children }) => (
        <QueryClientProvider client={createQueryClient()}>
          <AuthProvider>{children}</AuthProvider>
        </QueryClientProvider>
      ),
    });
    act(() => {
      result.current.take();
    });
    await advance(100);
    act(() => {
      result.current.endForEmergencyStop('rbt-sim-amr-0002');
    });
    const count = fetchMock.mock.calls.length;
    await advance(300);
    expect(result.current.driving.kind).toBe('driving');
    expect(fetchMock.mock.calls).toHaveLength(count + 3);
    act(() => {
      result.current.endForEmergencyStop(ROBOT_1);
    });
    expect(result.current.driving.kind).toBe('ended');
  });

  it('keeps the focus when control arrives while the operator is on it', async () => {
    const take = heldBack();
    await openRobot1(drivingRoutes({ [TAKE_1]: take.reply }));
    clickTake();
    moveFocusTo(button('Emergency stop Robot 1'));
    take.send(takenAnswer());
    await advance(0);
    expect(driveStatus()).toContain('You have control of Robot 1');
    expect(document.activeElement).toBe(button('Emergency stop Robot 1'));
  });

  it('while control is being taken: the late 201 starts nothing', async () => {
    const take = heldBack();
    const { requests, orders } = await openRobot1(drivingRoutes({ [TAKE_1]: take.reply }));
    clickTake();
    await advance(100);
    fireEvent.click(button('Emergency stop Robot 1'));
    take.send(takenAnswer());
    await advance(1_000);
    expect(requests(STOP_1)).toHaveLength(1);
    expect(orders()).toHaveLength(0);
    // The operator never had control.
    expect(driveStatus()).toContain('You did not get control of Robot 1');
    expect(driveStatus()).not.toContain('Your driving');
  });
});

describe('leaving (rule 7)', () => {
  const leaving: [string, () => void][] = [
    ['another robot', () => fireEvent.click(button('R3, rbt-sim-amr-0003'))],
    ['another tab', () => fireEvent.click(screen.getByRole('tab', { name: 'Overview' }))],
    ['a logout', () => fireEvent.click(button('Log out'))],
  ];

  it.each(leaving)('stops the orders on %s, and does not release', async (_name, leave) => {
    const { requests, orders } = await openAndTakeControl(drivingRoutes({ [DRIVE_1]: hang }));
    keyDown('ArrowUp');
    expect(drivePanel().textContent).toContain(
      'If you choose another robot or another tab, it stops by itself after 0.3 s and waits there.',
    );
    leave();
    const count = orders().length;
    expect(orders().every(({ signal }) => signal?.aborted)).toBe(true);
    await advance(3_000);
    expect(orders()).toHaveLength(count);
    expect(requests(RELEASE_1)).toHaveLength(0);
  });

  it.each(leaving)('a late "take control" after %s starts nothing', async (_name, leave) => {
    const take = heldBack();
    const { orders } = await openRobot1(drivingRoutes({ [TAKE_1]: take.reply }));
    clickTake();
    await advance(100);
    leave();
    take.send(takenAnswer());
    await advance(1_000);
    expect(orders()).toHaveLength(0);
  });

  it('comes back to a robot that nobody drives, and leaves the focus where it was', async () => {
    await openAndTakeControl();
    const other = button('R3, rbt-sim-amr-0003');
    act(() => {
      other.focus();
      other.click();
    });
    expect(document.activeElement).toBe(other);
    expect(screen.queryByRole('button', { name: 'Release control' })).toBeNull();
    fireEvent.click(button(`R1, ${ROBOT_1}`));
    expect(driveStatus()).toBe('');
    button('Take control');
  });
});
