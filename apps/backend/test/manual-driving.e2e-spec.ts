// Manual driving in process (ADR-0027): the real AppModule, guards, HTTP setup and command channel,
// a real `ws` client playing the simulator, and fakes for the stores. The 5 seconds of silence and
// the rate limit use a clock that the tests move. The Testcontainers suite covers the real database.
import { randomBytes } from 'node:crypto';
import type { AddressInfo } from 'node:net';

import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import request from 'supertest';

import { AppModule } from '../src/app.module';
import { configureApp } from '../src/bootstrap';
import type { Role } from '../src/common/auth/roles';
import { PG_POOL } from '../src/infrastructure/postgres/postgres.module';
import { REDIS_CLIENT } from '../src/infrastructure/redis/redis.module';
import {
  ACCESS_TOKEN_SERVICE,
  USER_REPOSITORY,
  type AccessTokenService,
} from '../src/modules/auth/application/ports';
import {
  COMMAND_REPOSITORY,
  CONTROL_CLOCK,
  CONTROL_TIMEOUTS,
} from '../src/modules/control/application/ports';
import { ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';
import { RobotClient, eventually } from './fakes/robot-client';
import { InMemoryCommandRepository } from './fakes/robot-control';

const R1 = 'rbt-sim-amr-0001';
const UNKNOWN_SESSION = '0193b0a0-0000-7000-8000-0000000000ff';
const ACCEPTED = { result: 'ACCEPTED', reason: null };

interface Caller {
  id: string;
  role: Role;
}
const SIMULATOR: Caller = { id: '11111111-1111-4111-8111-111111111111', role: 'SIMULATOR' };
const ADMIN: Caller = { id: '22222222-2222-4222-8222-222222222222', role: 'ADMIN' };
const OPERATOR: Caller = { id: '33333333-3333-4333-8333-333333333333', role: 'FLEET_OPERATOR' };
const OTHER: Caller = { id: '55555555-5555-4555-8555-555555555555', role: 'FLEET_OPERATOR' };

describe('manual driving (e2e, real WebSocket)', () => {
  let app: NestExpressApplication;
  let channelUrl: string;
  let nowMs = Date.parse('2026-12-28T10:00:00.000Z');
  const logs: string[] = [];
  const commands = new InMemoryCommandRepository();
  const clients: RobotClient[] = [];

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'info';
    process.env.NODE_ENV = 'test';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');
    const registry = new InMemoryRobotRepository();
    registry.robots.set(R1, {
      robotId: R1,
      serialNumber: 'SIM-AMR-0001',
      model: 'sim-amr-v1',
      siteId: 'warehouse-1',
      capabilities: ['navigate'],
      firmwareVersion: null,
      softwareVersion: null,
      lifecycleState: 'ACTIVE',
      registeredAt: new Date('2026-12-07T10:00:00.000Z'),
    });
    const moduleRef = await Test.createTestingModule({
      imports: [AppModule.forRoot({ logDestination: { write: (line) => logs.push(line) } })],
    })
      .overrideProvider(PG_POOL)
      .useValue({ query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn() })
      .overrideProvider(REDIS_CLIENT)
      .useValue({ ping: jest.fn().mockResolvedValue('PONG'), isOpen: false, destroy: jest.fn() })
      .overrideProvider(USER_REPOSITORY)
      .useValue({
        findByEmail: jest.fn().mockResolvedValue(null),
        findById: () =>
          Promise.resolve({
            ...SIMULATOR,
            email: 'simulator@robofleet.local',
            passwordHash: '$argon2id$never-used',
          }),
        upsert: jest.fn(),
      })
      .overrideProvider(ROBOT_REPOSITORY)
      .useValue(registry)
      .overrideProvider(COMMAND_REPOSITORY)
      .useValue(commands)
      .overrideProvider(CONTROL_CLOCK)
      .useValue(() => new Date(nowMs))
      .overrideProvider(CONTROL_TIMEOUTS)
      .useValue({ commandMs: 1_000, helloMs: 5_000, retryMs: 50 })
      .compile();
    // Nest declares its options as a class, but documents (and only reads) plain object literals.
    // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
    app = moduleRef.createNestApplication<NestExpressApplication>({ bufferLogs: true });
    configureApp(app);
    await app.listen(0, '127.0.0.1');
    const { port } = app.getHttpServer().address() as AddressInfo;
    channelUrl = `ws://127.0.0.1:${String(port)}/api/v1/robot-channel`;
  });

  afterAll(async () => {
    await app.close();
  });

  beforeEach(() => {
    logs.length = 0;
    commands.rows.clear();
    commands.database = 'up';
    nowMs += 60_000; // No session of the previous test is alive.
  });

  afterEach(async () => {
    await Promise.all(clients.splice(0).map((client) => client.disconnect()));
  });

  async function tokenOf(caller: Caller): Promise<string> {
    const tokens = app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
    return (await tokens.issue(caller)).accessToken;
  }

  /** A simulator that accepts every command, once the backend has handled its hello. */
  async function connectRobot(): Promise<RobotClient> {
    const client = await RobotClient.connect(channelUrl, await tokenOf(SIMULATOR));
    clients.push(client);
    client.answer = ACCEPTED;
    logs.length = 0;
    client.hello(R1);
    await eventually(() => logs.find((l) => l.includes('Robots connected to the command channel')));
    return client;
  }

  async function post(path: string, caller: Caller, body?: string | object) {
    const response = await request(app.getHttpServer())
      .post(`/api/v1/robots/${path}`)
      .set('Authorization', `Bearer ${await tokenOf(caller)}`)
      .set('Content-Type', 'application/json')
      .send(body);
    return { status: response.status, body: response.body as Record<string, unknown> };
  }

  const take = (caller = OPERATOR, robotId = R1) => post(`${robotId}/manual-control`, caller);
  const drive = (sessionId: string, order: string | object, caller = OPERATOR) =>
    post(`${R1}/manual-control/${sessionId}/drive`, caller, order);
  const release = (sessionId: string, caller = OPERATOR) =>
    post(`${R1}/manual-control/${sessionId}/release`, caller);
  const forward = (sequence: number) => ({ sequence, linear_mps: 0.8, angular_radps: -0.5 });

  async function takeOk(caller = OPERATOR): Promise<string> {
    const response = await take(caller);
    expect(response).toEqual({
      status: 201,
      body: { session_id: expect.any(String) as string, robot_id: R1 },
    });
    return response.body.session_id as string;
  }

  /** Drives until the backend has handled what the robot reported. */
  function driveUntil(sessionId: string, status: number, state?: string) {
    let sequence = 100;
    return eventually(async () => {
      nowMs += 40; // Below 30 orders per second.
      const response = await drive(sessionId, forward((sequence += 1)));
      const isExpected = response.status === status && response.body.state === state;
      return isExpected ? response : undefined;
    });
  }

  it('takes control, drives with the position in the answer, and releases', async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();

    expect(await drive(sessionId, forward(1))).toEqual({
      status: 200,
      body: { state: null, last_sequence: null, pose: null, velocity: null },
    });
    robot.drivingState(R1, sessionId, { last_sequence: 1 });
    expect((await driveUntil(sessionId, 200, 'DRIVING')).body).toEqual({
      state: 'DRIVING',
      last_sequence: 1,
      pose: { frame_id: 'map', x_m: 12.4, y_m: 3.25, yaw_rad: 1.5 },
      velocity: { linear_x_mps: 0.8, angular_z_radps: -0.5 },
    });
    expect(robot.drives[0]).toMatchObject({ robot_id: R1, session_id: sessionId, ...forward(1) });

    expect(await release(sessionId)).toEqual({
      status: 200,
      body: { session_id: sessionId, robot_id: R1 },
    });
    expect(robot.commands.map((c) => [c.type, c.session_id])).toEqual([
      ['START_MANUAL', sessionId],
      ['END_MANUAL', sessionId],
    ]);
    // Who took and released control, and no row per order.
    expect([...commands.rows.values()].map((row) => [row.type, row.requestedBy])).toEqual([
      ['START_MANUAL', OPERATOR.id],
      ['END_MANUAL', OPERATOR.id],
    ]);
  });

  it('lets one of two simultaneous requests take control', async () => {
    const robot = await connectRobot();

    const responses = await Promise.all([take(OPERATOR), take(OTHER)]);

    expect(responses.map((r) => r.status).sort()).toEqual([201, 409]);
    expect(robot.commands).toHaveLength(1);
  });

  it('lets an ADMIN take over, and tells the operator', async () => {
    const robot = await connectRobot();
    const oldSession = await takeOk();

    const newSession = await takeOk(ADMIN);

    robot.drivingState(R1, oldSession, { state: 'ENDED', end_reason: 'replaced' });
    const lost = await drive(oldSession, forward(1));
    expect(lost.status).toBe(409);
    expect(lost.body.detail).toContain('another driving session replaced this one');
    expect((await drive(newSession, forward(1), ADMIN)).status).toBe(200);
    expect((await take(OPERATOR)).status).toBe(409);
  });

  it('keeps the operator in control when the robot refuses the ADMIN', async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();
    robot.answer = { result: 'REJECTED', reason: 'charging_or_returning' };

    const refused = await take(ADMIN);

    expect(refused.status).toBe(409);
    expect(refused.body.detail).toContain('charging or going back');
    expect((await drive(sessionId, forward(1))).status).toBe(200);
  });

  it("does not let anyone use someone else's session, not even an ADMIN", async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();

    for (const caller of [OTHER, ADMIN]) {
      expect((await drive(sessionId, forward(1), caller)).status).toBe(409);
      expect((await release(sessionId, caller)).status).toBe(409);
    }

    expect(robot.drives).toEqual([]);
    expect(robot.commands).toHaveLength(1);
  });

  it.each(['', `/${UNKNOWN_SESSION}/drive`, `/${UNKNOWN_SESSION}/release`])(
    'needs a token and an operator role (manual-control%s)',
    async (route) => {
      const path = `${R1}/manual-control${route}`;
      await request(app.getHttpServer()).post(`/api/v1/robots/${path}`).expect(401);

      const roles = ['ROBOTICS_ENGINEER', 'MAINTENANCE_ENGINEER', 'OBSERVER'] as const;
      for (const role of roles) {
        expect((await post(path, { id: OTHER.id, role }, forward(1))).status).toBe(403);
      }
      expect(commands.rows.size).toBe(0);
    },
  );

  it.each([
    ['no body', undefined],
    ['an array', '[]'],
    ['an array with an order', JSON.stringify([forward(1)])],
    ['no sequence', '{"linear_mps":0,"angular_radps":0}'],
    ['sequence 0', JSON.stringify(forward(0))],
    ['a sequence with decimals', JSON.stringify(forward(1.5))],
    ['a sequence above 2^53', '{"sequence":1e300,"linear_mps":0,"angular_radps":0}'],
    ['a sequence as text', '{"sequence":"1","linear_mps":0,"angular_radps":0}'],
    ['too fast', JSON.stringify({ ...forward(1), linear_mps: 1.01 })],
    ['too fast backwards', JSON.stringify({ ...forward(1), linear_mps: -1.01 })],
    ['turning too fast', JSON.stringify({ ...forward(1), angular_radps: 1.51 })],
    ['an infinite speed', '{"sequence":1,"linear_mps":1e999,"angular_radps":0}'],
    ['a speed as text', '{"sequence":1,"linear_mps":"0.5","angular_radps":0}'],
    ['a null speed', '{"sequence":1,"linear_mps":0,"angular_radps":null}'],
    ['an unknown field', JSON.stringify({ ...forward(1), robot_id: 'rbt-other' })],
  ])('refuses an order with %s, which never reaches the robot', async (_case, body) => {
    const robot = await connectRobot();
    const sessionId = await takeOk();

    expect((await drive(sessionId, body as string)).status).toBe(400);

    // A valid order after it is the first one the robot sees, on a connection still open.
    expect((await drive(sessionId, forward(1))).status).toBe(200);
    await eventually(() => (robot.drives.length > 0 ? true : undefined));
    expect(robot.drives.map((order) => order.sequence)).toEqual([1]);
  });

  it('answers 400 for a bad robot or session id, and 409 for a session it does not know', async () => {
    expect((await take(OPERATOR, 'live')).status).toBe(400);
    expect((await drive('not-a-uuid', forward(1))).status).toBe(400);
    const unknown = await drive(UNKNOWN_SESSION, forward(1));
    expect(unknown.status).toBe(409);
    expect(unknown.body.detail).toContain('Take control again');
  });

  it('answers 404 for an unknown robot, 503 when it is offline and 504 when it is silent', async () => {
    expect((await take(OPERATOR, 'rbt-ghost')).status).toBe(404);
    const offline = await take();
    expect(offline.status).toBe(503);
    expect(offline.body.detail).toContain('not connected');

    const robot = await connectRobot();
    robot.answer = undefined;
    const silent = await take();
    expect(silent.status).toBe(504);
    expect(silent.body.detail).toContain('it stands still and may refuse missions for 5 seconds');
    // The next command the robot sees is a new start: nothing was sent in between.
    robot.answer = ACCEPTED;
    await takeOk();
    expect(robot.commands.map((c) => c.type)).toEqual(['START_MANUAL', 'START_MANUAL']);
  });

  it('answers 503 without the database, and says that a released robot stops by itself', async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();
    commands.database = 'down';

    expect((await drive(sessionId, forward(1))).status).toBe(200);
    const released = await release(sessionId);

    expect(released.status).toBe(503);
    expect(released.body.detail).toContain('stops by itself');
    expect((await drive(sessionId, forward(2))).status).toBe(409);
    expect((await take()).status).toBe(503);
    await eventually(() => (robot.drives.length > 0 ? true : undefined));
    expect(robot.drives.map((order) => order.sequence)).toEqual([1]);
  });

  it('ends the session at an emergency stop, before the robot says so', async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();

    expect((await post(`${R1}/emergency-stop`, OTHER)).status).toBe(200);
    expect((await post(`${R1}/emergency-stop/reset`, OTHER)).status).toBe(200);

    const refused = await drive(sessionId, forward(1));
    expect(refused.status).toBe(409);
    expect(refused.body.detail).toContain('an emergency stop was requested');
    expect(robot.drives).toEqual([]);
  });

  it('ends the session 5 s after a simulator restart, although the browser keeps sending', async () => {
    const before = await connectRobot();
    const sessionId = await takeOk();
    before.drivingState(R1, sessionId);
    await driveUntil(sessionId, 200, 'DRIVING');
    await before.disconnect();
    const restarted = await connectRobot();

    nowMs += 4_900;
    expect((await drive(sessionId, forward(500))).status).toBe(200);
    nowMs += 4_900;
    const ended = await drive(sessionId, forward(501));

    expect(ended.status).toBe(409);
    expect(ended.body.detail).toContain('no longer reports this session');
    await takeOk(OTHER);
    expect(restarted.drives.map((order) => order.sequence)).toEqual([500]);
  });

  it('answers 429 to more than 30 orders in one second', async () => {
    const robot = await connectRobot();
    const sessionId = await takeOk();
    for (let sequence = 1; sequence <= 30; sequence += 1) {
      expect((await drive(sessionId, forward(sequence))).status).toBe(200);
    }

    const refused = await drive(sessionId, forward(31));

    expect(refused.status).toBe(429);
    expect(refused.body.detail).toContain('At most 30 of these requests in 1 s');
    await eventually(() => (robot.drives.length >= 30 ? true : undefined));
    expect(robot.drives).toHaveLength(30);
  });

  it('answers 429 to a user who takes control again and again, but still stops the robot', async () => {
    const robot = await connectRobot();
    for (let i = 0; i < 10; i += 1) {
      await takeOk();
    }

    const refused = await take();

    expect(refused.status).toBe(429);
    expect(refused.body.detail).toContain('At most 10 of these requests in 10 s');
    expect(commands.rows.size).toBe(10);
    await takeOk(ADMIN);
    expect((await post(`${R1}/emergency-stop`, OPERATOR)).status).toBe(200);
    expect(robot.commands.at(-1)?.type).toBe('EMERGENCY_STOP');
  });

  it('writes no request line for a successful order, and one for everything else', async () => {
    await connectRobot();
    const sessionId = await takeOk();
    await drive(sessionId, forward(1));
    await drive(sessionId, forward(0));
    await release(sessionId);
    await drive(sessionId, forward(2));

    const requests = await eventually(() => {
      const lines = logs
        .map(
          (line) =>
            JSON.parse(line) as {
              msg: string;
              req?: { url: string };
              res?: { statusCode: number };
            },
        )
        .filter((line) => line.msg === 'request completed')
        .map((line) => [line.req?.url.split('/').at(-1), line.res?.statusCode]);
      return lines.length >= 4 ? lines : undefined;
    });
    expect(requests).toEqual([
      ['manual-control', 201],
      ['drive', 400],
      ['release', 200],
      ['drive', 409],
    ]);
  });
});
