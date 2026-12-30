import { vi } from 'vitest';

import type { Mission } from '../api/missions';
import type { Connectivity, LiveSnapshot, RobotLiveState } from '../api/types';

/** A snapshot shaped like the warehouse-1 scenario: 5 robots, one 8 s behind, one never seen. */
export function snapshotFixture(): LiveSnapshot {
  const base: Omit<RobotLiveState, 'robot_id'> = {
    connectivity: 'ONLINE',
    operational_status: 'MOVING',
    pose: { frame_id: 'map', x_m: 10, y_m: 5, yaw_rad: 0 },
    battery_percentage: 87.4,
    charging: false,
    temperature_c: 31.26,
    mission_id: null,
    mission_progress_percent: null,
    last_seen_at: '2026-01-01T08:02:10.000Z',
  };
  return {
    generated_at: '2026-12-09T10:00:00.000Z',
    items: [
      { ...base, robot_id: 'rbt-sim-amr-0001' },
      {
        ...base,
        robot_id: 'rbt-sim-amr-0002',
        operational_status: 'CHARGING',
        battery_percentage: 12,
        charging: true,
        temperature_c: null,
        last_seen_at: '2026-01-01T08:02:07.500Z',
      },
      {
        ...base,
        robot_id: 'rbt-sim-amr-0003',
        operational_status: 'IDLE',
        last_seen_at: '2026-01-01T08:02:02.000Z',
      },
      {
        ...base,
        robot_id: 'rbt-sim-amr-0004',
        operational_status: 'EXECUTING_MISSION',
        mission_id: 'msn-0042',
        mission_progress_percent: 45,
      },
      {
        robot_id: 'rbt-sim-amr-0005',
        connectivity: 'UNKNOWN',
        operational_status: null,
        pose: null,
        battery_percentage: null,
        charging: null,
        temperature_c: null,
        mission_id: null,
        mission_progress_percent: null,
        last_seen_at: null,
      },
    ],
  };
}

/** The fixture with every robot that has reported in one connectivity; robot 5 never reported. */
export function snapshotWithConnectivity(connectivity: Connectivity): LiveSnapshot {
  const snapshot = snapshotFixture();
  return {
    ...snapshot,
    items: snapshot.items.map((robot) =>
      robot.last_seen_at === null ? robot : { ...robot, connectivity },
    ),
  };
}

/** Robot 1 on its way to point C, as the backend sends it. */
export function missionFixture(changes: Partial<Mission> = {}): Mission {
  return {
    mission_id: '0b6f1c1e-7a52-4c1e-9d0a-000000000001',
    robot_id: 'rbt-sim-amr-0001',
    target: { x_m: 30, y_m: 20 },
    state: 'IN_PROGRESS',
    failure_reason: null,
    created_at: '2026-12-28T09:41:07.000Z',
    started_at: '2026-12-28T09:41:07.000Z',
    ended_at: null,
    ...changes,
  };
}

export function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': status >= 400 ? 'application/problem+json' : 'application/json',
    },
  });
}

export function problem(status: number, title: string, detail?: string): Response {
  return jsonResponse(status, { type: 'about:blank', title, status, detail });
}

type Handler = (url: string, init: RequestInit | undefined) => Response | Promise<Response>;

/** Stubs global fetch with a router; returns the mock to inspect calls. */
export function stubFetch(handler: Handler) {
  const mock = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    return Promise.resolve(handler(url, init));
  });
  vi.stubGlobal('fetch', mock);
  return mock;
}

export const LOGIN_OK = {
  access_token: 'test-token',
  token_type: 'Bearer',
  expires_in_s: 900,
  role: 'OBSERVER',
};

/** The JSON body a mocked fetch call was made with (requestJson always sends a string). */
export function jsonBody(init: RequestInit | undefined): unknown {
  return typeof init?.body === 'string' ? (JSON.parse(init.body) as unknown) : undefined;
}

/**
 * A `text/event-stream` response whose chunks the test sends by hand (the assistant's stream
 * route), so a test can check the page between two events.
 */
export function sseResponse() {
  const encoder = new TextEncoder();
  let controller: ReadableStreamDefaultController<Uint8Array> | null = null;
  let cancelled = false;
  const body = new ReadableStream<Uint8Array>({
    start(started) {
      controller = started;
    },
    cancel() {
      cancelled = true;
    },
  });
  return {
    response: new Response(body, {
      status: 200,
      headers: { 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-cache, no-transform' },
    }),
    send(text: string) {
      controller?.enqueue(encoder.encode(text));
    },
    close() {
      controller?.close();
    },
    /** True once the page cancelled the body (an abort, or the reader done after `final`). */
    isCancelled() {
      return cancelled;
    },
  };
}

/** One SSE event as the fleet agent writes it (`api/contract/stream_events.py` `sse`). */
export function sseEvent(event: string, data: unknown): string {
  return `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
}
