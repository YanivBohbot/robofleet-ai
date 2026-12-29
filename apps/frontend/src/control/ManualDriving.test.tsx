import { act, fireEvent, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { SESSION_ID, advance, drivingState, hangUntilAborted } from '../test/driving';
import {
  DRIVE_1,
  RELEASE_1,
  ROBOT_1,
  TAKE_1,
  button,
  clickTake,
  drivePanel,
  driveStatus,
  drivingRoutes,
  heldBack,
  keyDown,
  openAndTakeControl,
  openRobot1,
  takenAnswer,
} from '../test/drivingApp';
import { jsonResponse, problem } from '../test/fixtures';

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

const hang = (init: RequestInit | undefined) => hangUntilAborted<Response>(init?.signal);

afterEach(() => {
  vi.useRealTimers();
});

describe('take control', () => {
  it('says "you have control" only after the 201 (rule 10)', async () => {
    const take = heldBack();
    const { orders } = await openRobot1(drivingRoutes({ [TAKE_1]: take.reply }));
    expect(drivePanel().textContent).toContain('Robot 1 stands still until you drive it.');
    clickTake();
    await advance(500);
    expect(driveStatus()).toBe('Waiting for Robot 1 to confirm. You do not have control yet.');
    expect(orders()).toHaveLength(0);
    take.send(takenAnswer());
    await advance(0);
    expect(driveStatus()).toContain('You have control of Robot 1');
    expect(orders()).toHaveLength(1);
    await advance(100);
    expect(driveStatus()).toContain('Standing still');
  });

  it.each([
    ['another robot', jsonResponse(201, { session_id: SESSION_ID, robot_id: 'rbt-sim-amr-0002' })],
    ['a 200', jsonResponse(200, { session_id: SESSION_ID, robot_id: ROBOT_1 })],
    ['no session id', jsonResponse(201, { session_id: '../x', robot_id: ROBOT_1 })],
  ])('does not believe an answer with %s (rule 10)', async (_name, answer) => {
    const { orders } = await openAndTakeControl(drivingRoutes({ [TAKE_1]: () => answer }));
    expect(driveStatus()).toContain('You did not get control of Robot 1');
    expect(driveStatus()).toContain('The answer could not be read.');
    await advance(500);
    expect(orders()).toHaveLength(0);
  });

  it('shows why the API refused, as text, and can be tried again', async () => {
    const detail = 'It is on a mission: cancel the mission first. <img src=x onerror=alert(1)>';
    const routes = drivingRoutes({ [TAKE_1]: () => problem(409, 'Conflict', detail) });
    await openAndTakeControl(routes);
    expect(driveStatus()).toBe(`You did not get control of Robot 1${detail}`);
    expect(drivePanel().querySelector('img')).toBeNull();
    routes[TAKE_1] = takenAnswer;
    clickTake();
    await advance(0);
    expect(driveStatus()).toContain('You have control of Robot 1');
  });

  it('starts one session on a double click, and one loop in StrictMode (rule 11)', async () => {
    const { requests, orders } = await openRobot1(drivingRoutes());
    const take = button('Take control');
    // Both clicks before React can render again.
    act(() => {
      take.click();
      take.click();
    });
    await advance(1_000);
    expect(requests(TAKE_1)).toHaveLength(1);
    expect(orders().map(({ order }) => order.sequence)).toEqual([
      1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11,
    ]);
  });
});

describe('while driving', () => {
  it('draws the robot from the answers, and from the poll when they have no pose', async () => {
    const routes = drivingRoutes();
    await openAndTakeControl(routes);
    const marker = () =>
      document.querySelector(`[data-robot-id="${ROBOT_1}"] .robot__body`)?.getAttribute('cx');
    const others = () =>
      [...document.querySelectorAll('.robot__body')].map((body) => body.getAttribute('cx'));
    // 28 + x * 20 in SVG units: x is 12 m in the answers, 10 m in the poll.
    expect(marker()).toBe('268');
    expect(others().filter((cx) => cx === '228')).toHaveLength(3);
    routes[DRIVE_1] = () => jsonResponse(200, drivingState({ last_sequence: 9, pose: null }));
    await advance(100);
    expect(marker()).toBe('228');
  });

  it('shows the state and the speed that the robot reports (rule 10)', async () => {
    const routes = drivingRoutes();
    await openAndTakeControl(routes);
    keyDown('ArrowUp');
    await advance(100);
    expect(driveStatus()).toContain('Driving');
    expect(drivePanel().textContent).toContain('0.60 m/s');
    routes[DRIVE_1] = () => jsonResponse(200, drivingState({ state: 'HALTED', last_sequence: 3 }));
    await advance(100);
    expect(driveStatus()).toContain('Stopped by itself: no orders');
    // Answers go on, but the robot reports nothing new.
    routes[DRIVE_1] = () => jsonResponse(200, drivingState({ last_sequence: 3 }));
    await advance(1_100);
    expect(driveStatus()).toContain('The robot reports nothing');
    expect(drivePanel().textContent).not.toContain('m/s');
  });

  it('announces changes of state only, not every answer', async () => {
    await openAndTakeControl();
    await advance(200);
    const region = drivePanel().querySelector('[role="status"]');
    if (region === null) throw new Error('no live region');
    const changes: MutationRecord[] = [];
    const observer = new MutationObserver((records) => changes.push(...records));
    observer.observe(region, { childList: true, characterData: true, subtree: true });
    await advance(2_000);
    expect(changes).toHaveLength(0);
    keyDown('ArrowUp');
    await advance(2_000);
    observer.disconnect();
    expect(changes).toHaveLength(1);
  });
});

describe('a lost connection (rule 8)', () => {
  it('says so after 1 s, ends after 5 s, and never takes control again by itself', async () => {
    const routes = drivingRoutes();
    const { requests, orders } = await openAndTakeControl(routes);
    keyDown('ArrowUp');
    await advance(500);
    routes[DRIVE_1] = hang;
    await advance(1_100);
    expect(driveStatus()).toContain('No order confirmed');
    expect(driveStatus()).toContain('Without orders, Robot 1 stops by itself.');
    await advance(4_000);
    expect(driveStatus()).toBe(
      'Your driving of Robot 1 ended' +
        'No order was confirmed for 5 seconds.' +
        'Without orders, a driven robot stops by itself and waits.' +
        'Check what Robot 1 does, then take control again or send it on a mission.',
    );
    const count = orders().length;
    routes[DRIVE_1] = drivingRoutes()[DRIVE_1] ?? hang;
    await advance(10_000);
    expect(orders()).toHaveLength(count);
    expect(requests(TAKE_1)).toHaveLength(1);
    button('Take control');
  });

  it('does not say "no answer" when the backend refuses each order, and shows why', async () => {
    const detail = 'Robot 1 is not connected: the order was not sent.';
    await openAndTakeControl(
      drivingRoutes({ [DRIVE_1]: () => problem(503, 'Unavailable', detail) }),
    );
    await advance(2_000);
    expect(driveStatus()).toContain('No order confirmed');
    expect(driveStatus()).not.toMatch(/no answer/i);
    await advance(3_000);
    expect(driveStatus()).toContain('No order was confirmed for 5 seconds.');
    expect(driveStatus()).toContain(`Last answer: ${detail}`);
    expect(driveStatus()).not.toMatch(/no answer/i);
  });

  it('goes on when the answers come back in time', async () => {
    const routes = drivingRoutes({
      [DRIVE_1]: () => problem(503, 'Unavailable', 'Not connected.'),
    });
    await openAndTakeControl(routes);
    await advance(2_000);
    expect(driveStatus()).toContain('No order confirmed');
    routes[DRIVE_1] = drivingRoutes()[DRIVE_1] ?? hang;
    await advance(200);
    expect(driveStatus()).toContain('Standing still');
  });
});

describe('errors (rule 9)', () => {
  it('ends with the detail of a 409, for example when another session replaced this one', async () => {
    const routes = drivingRoutes();
    const { orders } = await openAndTakeControl(routes);
    const detail = 'You no longer drive robot 1: another driving session replaced this one.';
    routes[DRIVE_1] = () => problem(409, 'Conflict', detail);
    await advance(100);
    const count = orders().length;
    await advance(2_000);
    expect(driveStatus()).toContain(detail);
    expect(orders()).toHaveLength(count);
    expect(orders().every(({ signal }) => signal?.aborted === false)).toBe(true);
    // Someone else may be moving it.
    expect(driveStatus()).not.toContain('waits');
  });

  it('ends on an unreadable answer', async () => {
    const routes = drivingRoutes();
    await openAndTakeControl(routes);
    routes[DRIVE_1] = () => new Response('<html>');
    await advance(100);
    expect(driveStatus()).toContain('The answer could not be read.');
  });

  it('goes to the login on a 401', async () => {
    const routes = drivingRoutes();
    const { orders } = await openAndTakeControl(routes);
    routes[DRIVE_1] = () => problem(401, 'Unauthorized');
    await advance(100);
    screen.getByRole('button', { name: 'Log in' });
    const count = orders().length;
    await advance(2_000);
    expect(orders()).toHaveLength(count);
  });
});

describe('release (rule 10)', () => {
  it('stops the orders first, and says "released" only after the 200', async () => {
    const release = heldBack();
    const { orders, requests } = await openAndTakeControl(
      drivingRoutes({ [RELEASE_1]: release.reply }),
    );
    fireEvent.click(button('Release control'));
    const count = orders().length;
    await advance(1_000);
    expect(orders()).toHaveLength(count);
    expect(driveStatus()).not.toContain('You released');
    release.send(jsonResponse(200, { session_id: SESSION_ID, robot_id: ROBOT_1 }));
    await advance(0);
    expect(driveStatus()).toContain('You released Robot 1');
    expect(requests(RELEASE_1)).toHaveLength(1);
  });

  it('shows why it failed, and can be tried again', async () => {
    const detail = 'Robot 1 did not confirm in time. It may be moving on its own again.';
    const routes = drivingRoutes({ [RELEASE_1]: () => problem(504, 'Timeout', detail) });
    const { requests } = await openAndTakeControl(routes);
    fireEvent.click(button('Release control'));
    await advance(0);
    expect(driveStatus()).toBe(`The release of Robot 1 was not confirmed${detail}`);
    routes[RELEASE_1] = drivingRoutes()[RELEASE_1] ?? hang;
    fireEvent.click(button('Try the release again'));
    await advance(0);
    expect(requests(RELEASE_1)).toHaveLength(2);
    expect(driveStatus()).toContain('You released Robot 1');
    // The robot may have waited since the first try: a 200 does not prove that it left.
    expect(driveStatus()).toContain('If its session had already ended, it stayed where it was');
    expect(screen.queryByRole('button', { name: 'Try the release again' })).toBeNull();
  });
});
