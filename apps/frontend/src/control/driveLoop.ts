import type { DriveOrder, DrivingState, Motion } from '../api/manualControl';
import { ApiError } from '../api/http';
import { ContractError } from '../api/types';
import { STANDING_STILL, isStandingStill } from './heldMotion';
import { robotStatus, type RobotStatus } from './robotStatus';

export const ORDER_PERIOD_MS = 100;
/** A late order looks new to the backend, and would move the robot by surprise (ADR-0027). */
export const ORDER_TIMEOUT_MS = 500;
/** A browser opens about 6 connections to one host: the emergency stop must always find one free. */
export const MAX_PENDING_ORDERS = 2;
export const UNCONFIRMED_AFTER_MS = 1_000;
export const GIVE_UP_AFTER_MS = 5_000;

/** The session is over, or its answers make no sense. After any other error the next order tries. */
const ENDING_STATUSES = [400, 401, 403, 404, 409];

function endsDriving(error: unknown): boolean {
  return (
    error instanceof ContractError ||
    (error instanceof ApiError && ENDING_STATUSES.includes(error.status))
  );
}

interface PendingOrder {
  isMotion: boolean;
  controller: AbortController;
  timeout: ReturnType<typeof setTimeout>;
}

interface DriveLoopOptions {
  sendOrder: (order: DriveOrder, signal: AbortSignal) => Promise<DrivingState>;
  onReport: (report: DrivingState, status: RobotStatus) => void;
  /** At every tick, once no order was confirmed (200) for 1 s. */
  onUnconfirmed: () => void;
  /** The loop stopped by itself, because the session is over. */
  onEnd: (error: unknown) => void;
  /** The loop stopped by itself, after 5 s without a confirmed order. `detail` is the API's last. */
  onGiveUp: (detail: string | null) => void;
}

export interface DriveLoop {
  setMotion: (motion: Motion) => void;
  /** Aborts the pending orders and sends nothing more. */
  stop: () => void;
}

/**
 * Sends the motion orders of one driving session, about 10 per second, also to stand still. Plain
 * TypeScript and not an effect: a key press or an emergency stop must not wait for a render.
 */
export function startDriveLoop({
  sendOrder,
  onReport,
  onUnconfirmed,
  onEnd,
  onGiveUp,
}: DriveLoopOptions): DriveLoop {
  /** By sequence, oldest first. */
  const pending = new Map<number, PendingOrder>();
  let motion = STANDING_STILL;
  let sequence = 0;
  let lastMotionSequence = 0;
  let lastAnswered = 0;
  let lastConfirmedMs = performance.now();
  let lastAccepted = 0;
  let lastAcceptedMs = lastConfirmedMs;
  /** Why the backend does not take the orders, when it says so. */
  let lastDetail: string | null = null;
  let isStopped = false;

  /** False when the order was aborted meanwhile: its answer no longer counts. */
  function removePending(orderSequence: number): boolean {
    clearTimeout(pending.get(orderSequence)?.timeout);
    return pending.delete(orderSequence);
  }

  function abortOrder(orderSequence: number) {
    const controller = pending.get(orderSequence)?.controller;
    removePending(orderSequence);
    controller?.abort();
  }

  function send() {
    sequence += 1;
    const order: DriveOrder = { sequence, ...motion };
    const isMotion = !isStandingStill(motion);
    if (isMotion) {
      lastMotionSequence = sequence;
    }
    const controller = new AbortController();
    const timeout = setTimeout(() => {
      abortOrder(order.sequence);
    }, ORDER_TIMEOUT_MS);
    pending.set(order.sequence, { isMotion, controller, timeout });
    sendOrder(order, controller.signal).then(
      (report) => {
        if (removePending(order.sequence)) {
          receive(order.sequence, report);
        }
      },
      (error: unknown) => {
        if (!removePending(order.sequence)) {
          return;
        }
        if (endsDriving(error)) {
          stop();
          onEnd(error);
        } else if (error instanceof ApiError) {
          lastDetail = error.problem?.detail ?? lastDetail;
        }
      },
    );
  }

  function receive(orderSequence: number, report: DrivingState) {
    lastConfirmedMs = performance.now();
    lastDetail = null;
    if (orderSequence < lastAnswered) {
      return; // Two answers crossed: the newer one is already shown.
    }
    lastAnswered = orderSequence;
    if (report.last_sequence !== null && report.last_sequence > lastAccepted) {
      lastAccepted = report.last_sequence;
      lastAcceptedMs = lastConfirmedMs;
    }
    const isRecent = lastConfirmedMs - lastAcceptedMs < UNCONFIRMED_AFTER_MS;
    onReport(report, robotStatus(report, lastMotionSequence, isRecent));
  }

  function tick() {
    const unconfirmedMs = performance.now() - lastConfirmedMs;
    if (unconfirmedMs >= GIVE_UP_AFTER_MS) {
      stop();
      onGiveUp(lastDetail);
      return;
    }
    if (unconfirmedMs >= UNCONFIRMED_AFTER_MS) {
      onUnconfirmed();
    }
    // Otherwise skip this tick: a queue of orders would be late, and would block the browser.
    if (pending.size < MAX_PENDING_ORDERS) {
      send();
    }
  }

  function setMotion(next: Motion) {
    const isSame =
      next.linear_mps === motion.linear_mps && next.angular_radps === motion.angular_radps;
    if (isStopped || isSame) {
      return;
    }
    motion = next;
    if (isStandingStill(next)) {
      for (const [orderSequence, order] of pending) {
        if (order.isMotion) {
          abortOrder(orderSequence);
        }
      }
    }
    // A change never waits for the next tick: the newest order makes room for it. Not the oldest,
    // whose answer comes first: fast key presses would look like a lost connection.
    if (pending.size >= MAX_PENDING_ORDERS) {
      abortOrder(Math.max(...pending.keys()));
    }
    send();
  }

  function stop() {
    isStopped = true;
    clearInterval(timer);
    for (const orderSequence of pending.keys()) {
      abortOrder(orderSequence);
    }
  }

  const timer = setInterval(tick, ORDER_PERIOD_MS);
  send();
  return { setMotion, stop };
}
