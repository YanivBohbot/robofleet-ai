import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, NetworkError } from '../api/http';
import type { DriveOrder, DrivingState, Motion } from '../api/manualControl';
import { ContractError } from '../api/types';
import { drivingState, hangUntilAborted, reportOf } from '../test/driving';
import { startDriveLoop, type DriveLoop } from './driveLoop';
import { STANDING_STILL } from './heldMotion';

const FORWARD: Motion = { linear_mps: 0.6, angular_radps: 0 };
const FORWARD_LEFT: Motion = { linear_mps: 0.6, angular_radps: 1 };

interface SentOrder {
  order: DriveOrder;
  signal: AbortSignal;
  atMs: number;
}

let loop: DriveLoop;
let sent: SentOrder[];
const onReport = vi.fn();
const onUnconfirmed = vi.fn();
const onEnd = vi.fn();
const onGiveUp = vi.fn();

/** Starts a loop against a backend that answers with `answer`. */
function start(answer: (order: DriveOrder, signal: AbortSignal) => Promise<DrivingState>) {
  const startMs = performance.now();
  loop = startDriveLoop({
    sendOrder: (order, signal) => {
      sent.push({ order, signal, atMs: performance.now() - startMs });
      return answer(order, signal);
    },
    onReport,
    onUnconfirmed,
    onEnd,
    onGiveUp,
  });
}

const answers = (order: DriveOrder) => Promise.resolve(reportOf(order));
const hangs = (_order: DriveOrder, signal: AbortSignal) => hangUntilAborted<DrivingState>(signal);
const later = (ms: number) => (order: DriveOrder) =>
  new Promise<DrivingState>((resolve) => {
    setTimeout(() => {
      resolve(reportOf(order));
    }, ms);
  });

const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms);
const lastSent = () => sent[sent.length - 1];
const pendingOrders = () => sent.filter(({ signal }) => !signal.aborted);

beforeEach(() => {
  vi.useFakeTimers();
  sent = [];
  vi.clearAllMocks();
});

afterEach(() => {
  loop.stop();
  vi.useRealTimers();
});

describe('the orders (rule 3)', () => {
  it('go out every 100 ms, also to stand still, numbered from 1', async () => {
    start(answers);
    await pass(500);
    expect(sent.map(({ atMs }) => atMs)).toEqual([0, 100, 200, 300, 400, 500]);
    expect(sent.map(({ order }) => order.sequence)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(lastSent()?.order).toEqual({ sequence: 6, linear_mps: 0, angular_radps: 0 });
  });

  it('follow a change of motion at once, and the same motion adds none', async () => {
    start(answers);
    await pass(130);
    loop.setMotion(FORWARD);
    expect(lastSent()).toMatchObject({ order: { sequence: 3, ...FORWARD }, atMs: 130 });
    loop.setMotion({ ...FORWARD });
    expect(sent).toHaveLength(3);
    await pass(70);
    expect(lastSent()).toMatchObject({ order: { sequence: 4, ...FORWARD }, atMs: 200 });
  });
});

describe('late orders (rule 4)', () => {
  it('are aborted after 500 ms', async () => {
    start(hangs);
    await pass(499);
    expect(sent[0]?.signal.aborted).toBe(false);
    await pass(1);
    expect(sent[0]?.signal.aborted).toBe(true);
  });

  it('are aborted as soon as the motion ends, before the zero order that goes out at once', async () => {
    start(hangs);
    loop.setMotion(FORWARD);
    const motionOrder = lastSent();
    await pass(50);
    loop.setMotion(STANDING_STILL);
    expect(motionOrder?.signal.aborted).toBe(true);
    expect(lastSent()).toMatchObject({ order: { sequence: 3, ...STANDING_STILL }, atMs: 50 });
    expect(lastSent()?.signal.aborted).toBe(false);
  });

  it('are all aborted when the motion ends, even when there is room for the zero order', async () => {
    let isHanging = false;
    start((order, signal) => (isHanging ? hangs(order, signal) : answers(order)));
    await pass(50);
    isHanging = true;
    loop.setMotion(FORWARD);
    loop.setMotion(FORWARD_LEFT);
    loop.setMotion(STANDING_STILL);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([false, true, true, false]);
  });

  it('keep the order to stand still that is on its way when the motion ends', () => {
    start(hangs);
    loop.setMotion(FORWARD);
    loop.setMotion(STANDING_STILL);
    expect(sent.map(({ signal }) => signal.aborted)).toEqual([false, true, false]);
  });
});

describe('the pending requests (rule 5)', () => {
  it('are at most 2: a tick is skipped, never queued', async () => {
    start(hangs);
    await pass(400);
    expect(sent.map(({ atMs }) => atMs)).toEqual([0, 100]);
    // The first one is given up at 500 ms: only then is there room.
    await pass(100);
    expect(sent).toHaveLength(3);
    expect(pendingOrders()).toHaveLength(2);
  });

  it('are at most 2 when the motion changes too: an outdated order makes room', async () => {
    start(hangs);
    await pass(100);
    for (const motion of [FORWARD, FORWARD_LEFT, STANDING_STILL, FORWARD, STANDING_STILL]) {
      loop.setMotion(motion);
      expect(lastSent()?.order).toMatchObject(motion);
      expect(pendingOrders().length).toBeLessThanOrEqual(2);
      expect(lastSent()?.signal.aborted).toBe(false);
    }
  });
});

describe('a lost connection (rule 8)', () => {
  it('is told after 1 s, and ends the driving after 5 s', async () => {
    start(hangs);
    await pass(999);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    await pass(1);
    expect(onUnconfirmed).toHaveBeenCalled();
    await pass(3_999);
    expect(onGiveUp).not.toHaveBeenCalled();
    await pass(1);
    expect(onGiveUp).toHaveBeenCalledExactlyOnceWith(null);
    const count = sent.length;
    expect(pendingOrders()).toHaveLength(0);
    await pass(10_000);
    loop.setMotion(FORWARD);
    expect(sent).toHaveLength(count);
  });

  it('counts from the last answer, on a slow connection too', async () => {
    let isSlow = true;
    start((order, signal) => (isSlow ? later(300)(order) : hangs(order, signal)));
    await pass(8_000);
    expect(onUnconfirmed).not.toHaveBeenCalled();
    isSlow = false;
    await pass(4_000);
    expect(onUnconfirmed).toHaveBeenCalled();
    expect(onGiveUp).not.toHaveBeenCalled();
    await pass(1_500);
    expect(onGiveUp).toHaveBeenCalledExactlyOnceWith(null);
  });

  it('does not come from fast key presses on a slow connection', async () => {
    start(later(250));
    for (let press = 0; press < 40; press += 1) {
      loop.setMotion(FORWARD);
      await pass(80);
      loop.setMotion(STANDING_STILL);
      await pass(80);
    }
    expect(onUnconfirmed).not.toHaveBeenCalled();
    expect(onGiveUp).not.toHaveBeenCalled();
  });
});

describe('errors (rule 9)', () => {
  it.each([400, 401, 403, 404, 409])('ends the driving on a %i', async (status) => {
    const error = new ApiError(status, { detail: 'Why.' });
    start(() => Promise.reject(error));
    await pass(1_000);
    expect(onEnd).toHaveBeenCalledExactlyOnceWith(error);
    expect(sent).toHaveLength(1);
  });

  it('ends the driving on an unreadable answer', async () => {
    start(() => Promise.reject(new ContractError('state')));
    await pass(1_000);
    expect(onEnd).toHaveBeenCalledOnce();
  });

  it.each<[string, Error]>([
    ['429', new ApiError(429, { detail: 'Too many.' })],
    ['503', new ApiError(503, { detail: 'Not connected.' })],
    ['502 of a proxy', new ApiError(502, null)],
    ['network error', new NetworkError(null)],
  ])('goes on after a %s', async (_name, error) => {
    start((order) => (order.sequence < 5 ? Promise.reject(error) : answers(order)));
    await pass(1_000);
    expect(onEnd).not.toHaveBeenCalled();
    expect(onReport).toHaveBeenCalled();
    expect(sent.length).toBeGreaterThan(8);
  });

  it('keeps the last detail of the refused orders, until an order is confirmed', async () => {
    let refusal = new ApiError(429, { detail: 'Too many.' });
    start(() => Promise.reject(refusal));
    await pass(1_000);
    refusal = new ApiError(503, { detail: 'Not connected.' });
    await pass(1_000);
    refusal = new ApiError(502, null);
    await pass(3_000);
    expect(onEnd).not.toHaveBeenCalled();
    expect(onGiveUp).toHaveBeenCalledExactlyOnceWith('Not connected.');
  });

  it('forgets the detail once an order is confirmed', async () => {
    start((order, signal) => {
      if (order.sequence < 5) return Promise.reject(new ApiError(503, { detail: 'Old.' }));
      return order.sequence === 5 ? answers(order) : hangs(order, signal);
    });
    await pass(6_000);
    expect(onGiveUp).toHaveBeenCalledExactlyOnceWith(null);
  });
});

describe('the answers', () => {
  it('ignores an answer that a newer one overtook', async () => {
    const resolvers: ((report: DrivingState) => void)[] = [];
    start(
      () =>
        new Promise((resolve) => {
          resolvers.push(resolve);
        }),
    );
    await pass(100);
    resolvers[1]?.(drivingState({ last_sequence: 2 }));
    await pass(0);
    resolvers[0]?.(drivingState({ last_sequence: 1 }));
    await pass(0);
    expect(onReport).toHaveBeenCalledExactlyOnceWith(drivingState({ last_sequence: 2 }), 'still');
  });

  it('says when the robot itself has confirmed no order for 1 s', async () => {
    start(() => Promise.resolve(drivingState({ last_sequence: 1 })));
    await pass(900);
    expect(onReport).toHaveBeenLastCalledWith(expect.anything(), 'still');
    await pass(200);
    expect(onReport).toHaveBeenLastCalledWith(expect.anything(), 'no_report');
  });

  it('no longer count after the stop', async () => {
    let answer: (report: DrivingState) => void = () => undefined;
    start(
      () =>
        new Promise((resolve) => {
          answer = resolve;
        }),
    );
    loop.stop();
    answer(drivingState());
    await pass(10_000);
    expect(sent).toHaveLength(1);
    expect(sent[0]?.signal.aborted).toBe(true);
    expect(onReport).not.toHaveBeenCalled();
    expect(onEnd).not.toHaveBeenCalled();
  });
});
