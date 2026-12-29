import { once } from 'node:events';
import type { IncomingMessage } from 'node:http';
import { performance } from 'node:perf_hooks';

import { WebSocket } from 'ws';

import type { SentCommand, SentDrive, SentMessage } from './robot-control';

/** What the server answered to a WebSocket upgrade it refused. */
export interface RefusedUpgrade {
  status: number | undefined;
  authenticate: string | undefined;
}

/** A simulator as the backend sees it: a real WebSocket client (used by the e2e and int tests). */
export class RobotClient {
  readonly commands: SentCommand[] = [];
  /** The motion orders, which get no answer. */
  readonly drives: SentDrive[] = [];
  /** `performance.now()` when each command arrived, in the same order. */
  readonly arrivalTimesMs: number[] = [];
  /** Answers every command at once when set. */
  answer: { result: string; reason: string | null } | undefined;

  private constructor(private readonly socket: WebSocket) {
    socket.on('message', (data) => {
      const arrivedAtMs = performance.now();
      const message = JSON.parse((data as Buffer).toString()) as SentMessage;
      if (message.event === 'drive') {
        this.drives.push(message.data);
        return;
      }
      const command = message.data;
      this.commands.push(command);
      this.arrivalTimesMs.push(arrivedAtMs);
      if (this.answer !== undefined) {
        this.answerCommand(command, this.answer);
      }
    });
  }

  static async connect(url: string, token: string): Promise<RobotClient> {
    const socket = new WebSocket(url, { headers: { authorization: `Bearer ${token}` } });
    await once(socket, 'open');
    return new RobotClient(socket);
  }

  /** Expects the server to refuse the upgrade; fails if the connection opens. */
  static refused(url: string, headers: Record<string, string>): Promise<RefusedUpgrade> {
    return new Promise((resolve, reject) => {
      const socket = new WebSocket(url, { headers });
      socket.on('unexpected-response', (_request, response: IncomingMessage) => {
        resolve({
          status: response.statusCode,
          authenticate: response.headers['www-authenticate'],
        });
        response.resume();
        socket.terminate();
      });
      socket.on('open', () => {
        socket.terminate();
        reject(new Error('the connection was accepted'));
      });
      // terminate() before the connection opens also emits 'error'.
      socket.on('error', reject);
    });
  }

  sendText(text: string): void {
    this.socket.send(text);
  }

  send(event: string, data: object): void {
    this.sendText(JSON.stringify({ event, data }));
  }

  hello(...robotIds: string[]): void {
    this.send('hello', {
      robots: robotIds.map((robot_id) => ({
        robot_id,
        emergency_stopped: false,
        active_mission_id: null,
        last_mission: null,
      })),
    });
  }

  drivingState(robotId: string, sessionId: string, change: object = {}): void {
    this.send('driving_state', {
      robot_id: robotId,
      session_id: sessionId,
      state: 'DRIVING',
      end_reason: null,
      last_sequence: 0,
      pose: { frame_id: 'map', x_m: 12.4, y_m: 3.25, yaw_rad: 1.5 },
      velocity: { linear_x_mps: 0.8, angular_z_radps: -0.5 },
      ...change,
    });
  }

  answerCommand(command: SentCommand, answer: { result: string; reason: string | null }): void {
    const { command_id, robot_id } = command;
    this.send('command_result', { command_id, robot_id, ...answer });
  }

  /** The close code, once the server has closed the connection. */
  async closed(): Promise<number> {
    const [code] = (await once(this.socket, 'close')) as [number];
    return code;
  }

  async disconnect(): Promise<void> {
    if (this.socket.readyState !== this.socket.CLOSED) {
      const closed = once(this.socket, 'close');
      this.socket.close();
      await closed;
    }
  }
}

/** Polls until `check` returns a value, for effects that arrive a moment later. */
export async function eventually<T>(
  check: () => T | undefined | Promise<T | undefined>,
  timeoutMs = 3_000,
): Promise<T> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const value = await check();
    if (value !== undefined) {
      return value;
    }
    if (Date.now() > deadline) {
      throw new Error('the expected effect did not happen in time');
    }
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}
