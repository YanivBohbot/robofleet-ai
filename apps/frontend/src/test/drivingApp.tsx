import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { StrictMode } from 'react';
import { vi } from 'vitest';

import { Root, createQueryClient } from '../App';
import type { DriveOrder } from '../api/manualControl';
import { SESSION_ID, advance, reportOf } from './driving';
import { jsonBody, jsonResponse, stubFetch } from './fixtures';
import { backendAs, submitLogin } from './renderApp';

/** The whole app for the manual driving tests, in StrictMode like main.tsx. Mocked API only. */

export const ROBOT_1 = 'rbt-sim-amr-0001';
export const TAKE_1 = `/api/v1/robots/${ROBOT_1}/manual-control`;
export const DRIVE_1 = `${TAKE_1}/${SESSION_ID}/drive`;
export const RELEASE_1 = `${TAKE_1}/${SESSION_ID}/release`;
export const STOP_1 = `/api/v1/robots/${ROBOT_1}/emergency-stop`;

type Reply = (init: RequestInit | undefined) => Response | Promise<Response>;

/** The answers of the backend, by path. A test replaces the ones it is about, at any time. */
export type DrivingRoutes = Record<string, Reply>;

export function drivingRoutes(changes: DrivingRoutes = {}): DrivingRoutes {
  return {
    [TAKE_1]: takenAnswer,
    [DRIVE_1]: (init) => jsonResponse(200, reportOf(jsonBody(init) as DriveOrder)),
    [RELEASE_1]: () => jsonResponse(200, { session_id: SESSION_ID, robot_id: ROBOT_1 }),
    [STOP_1]: () => jsonResponse(200, { command_id: 'c', robot_id: ROBOT_1, result: 'ACCEPTED' }),
    ...changes,
  };
}

export function takenAnswer(): Response {
  return jsonResponse(201, { session_id: SESSION_ID, robot_id: ROBOT_1 });
}

/** An answer that the test sends when it wants. It ignores the abort, like a late one. */
export function heldBack() {
  let send: (response: Response) => void = () => undefined;
  const reply = () =>
    new Promise<Response>((resolve) => {
      send = resolve;
    });
  return {
    reply,
    send: (response: Response) => {
      send(response);
    },
  };
}

export interface SentRequest {
  path: string;
  order: DriveOrder;
  signal: AbortSignal | null | undefined;
}

/** Logs in as an operator, selects Robot 1, then switches to the fake clock. */
export async function openRobot1(routes: DrivingRoutes) {
  const fetchMock = stubFetch(backendAs('FLEET_OPERATOR', (url, init) => routes[url]?.(init)));
  render(
    <StrictMode>
      <Root queryClient={createQueryClient()} />
    </StrictMode>,
  );
  submitLogin();
  fireEvent.click(await screen.findByRole('button', { name: `R1, ${ROBOT_1}` }));
  vi.useFakeTimers();
  const requests = (path: string): SentRequest[] =>
    fetchMock.mock.calls
      .filter(([url]) => url === path)
      .map(([, init]) => ({
        path,
        order: jsonBody(init) as DriveOrder,
        signal: init?.signal,
      }));
  return {
    requests,
    orders: () => requests(DRIVE_1),
    lastOrder: () => requests(DRIVE_1).at(-1)?.order,
  };
}

export async function openAndTakeControl(routes: DrivingRoutes = drivingRoutes()) {
  const app = await openRobot1(routes);
  clickTake();
  await advance(0);
  return app;
}

export function clickTake() {
  fireEvent.click(button('Take control'));
}

export function button(name: string): HTMLButtonElement {
  return screen.getByRole<HTMLButtonElement>('button', { name });
}

export function drivePanel(): HTMLElement {
  return screen.getByRole('region', { name: 'Drive Robot 1' });
}

export function driveStatus(): string {
  return within(drivePanel()).getByRole('status').textContent;
}

export function driveControls(): HTMLElement {
  return screen.getByRole('group', { name: 'Drive controls of Robot 1' });
}

/** A key of the keyboard, on the element that has the focus. */
export function keyDown(code: string, init: KeyboardEventInit = {}): boolean {
  return fireEvent.keyDown(document.activeElement ?? document.body, { code, key: code, ...init });
}

export function keyUp(code: string, init: KeyboardEventInit = {}) {
  fireEvent.keyUp(document.activeElement ?? document.body, { code, key: code, ...init });
}

export function moveFocusTo(element: HTMLElement) {
  act(() => {
    element.focus();
  });
}
