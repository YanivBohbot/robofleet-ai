// The missions API in process: the real AppModule, guards, HTTP setup, command channel and wiring,
// with a real `ws` client playing the simulator, and fakes for the stores. The Testcontainers suite
// (test/backend.int-spec.ts) covers the real database and its unique index.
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
import { COMMAND_REPOSITORY, CONTROL_TIMEOUTS } from '../src/modules/control/application/ports';
import { ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import {
  LIVE_HASH_PIPELINE,
  liveRobotKey,
  type HashPipeline,
} from '../src/modules/live-state/adapters/redis-live-state.reader';
import { LIVE_STATE_CLOCK } from '../src/modules/live-state/application/ports';
import { MISSION_REPOSITORY } from '../src/modules/mission/application/ports';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';
import { InMemoryMissionRepository } from './fakes/missions';
import { RobotClient, eventually } from './fakes/robot-client';
import { InMemoryCommandRepository } from './fakes/robot-control';

const [R1, R2] = ['rbt-sim-amr-0001', 'rbt-sim-amr-0002'] as const;
const SIMULATOR_ID = '11111111-1111-4111-8111-111111111111';
const OPERATOR_ID = '33333333-3333-4333-8333-333333333333';
const TARGET = { x_m: 30, y_m: 20.5 };
const LIVE_HASH = {
  connectivity: 'ONLINE',
  operational_status: 'IDLE',
  battery_percentage: '80',
  charging: 'false',
  last_seen_at: '2026-12-28T10:00:00.000Z',
  last_sequence: '1',
  updated_at: '2026-12-28T10:00:00.000Z',
};
const NOW = new Date('2026-12-28T10:00:00.500Z');

interface MissionBody {
  mission_id: string;
  state: string;
  failure_reason: string | null;
  [field: string]: unknown;
}

describe('missions API (e2e, real WebSocket)', () => {
  let app: NestExpressApplication;
  let channelUrl: string;
  const missions = new InMemoryMissionRepository();
  const commands = new InMemoryCommandRepository();
  const live = new Map<string, Record<string, string>>();
  let redisIsDown = false;
  const clients: RobotClient[] = [];

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'silent';
    process.env.NODE_ENV = 'test';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');
    const registry = new InMemoryRobotRepository();
    for (const robotId of [R1, R2]) {
      registry.robots.set(robotId, {
        robotId,
        serialNumber: robotId.slice(4).toUpperCase(),
        model: 'sim-amr-v1',
        siteId: 'warehouse-1',
        capabilities: ['navigate'],
        firmwareVersion: null,
        softwareVersion: null,
        lifecycleState: 'ACTIVE',
        registeredAt: new Date('2026-12-07T10:00:00.000Z'),
      });
    }
    const pipeline: HashPipeline = (keys) =>
      redisIsDown
        ? Promise.reject(new Error('redis is down'))
        : Promise.resolve(keys.map((key) => live.get(key) ?? {}));

    const moduleRef = await Test.createTestingModule({ imports: [AppModule.forRoot()] })
      .overrideProvider(PG_POOL)
      .useValue({ query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn() })
      .overrideProvider(REDIS_CLIENT)
      .useValue({ ping: jest.fn().mockResolvedValue('PONG'), isOpen: false, destroy: jest.fn() })
      .overrideProvider(USER_REPOSITORY)
      .useValue({
        findByEmail: jest.fn().mockResolvedValue(null),
        findById: () =>
          Promise.resolve({
            id: SIMULATOR_ID,
            email: 'simulator@robofleet.local',
            role: 'SIMULATOR',
            passwordHash: '$argon2id$never-used',
          }),
        upsert: jest.fn(),
      })
      .overrideProvider(ROBOT_REPOSITORY)
      .useValue(registry)
      .overrideProvider(LIVE_HASH_PIPELINE)
      .useValue(pipeline)
      .overrideProvider(LIVE_STATE_CLOCK)
      .useValue(() => NOW)
      .overrideProvider(COMMAND_REPOSITORY)
      .useValue(commands)
      .overrideProvider(MISSION_REPOSITORY)
      .useValue(missions)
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
    missions.rows.clear();
    missions.isDown = false;
    redisIsDown = false;
    live.clear();
    live.set(liveRobotKey(R1), LIVE_HASH);
    live.set(liveRobotKey(R2), LIVE_HASH);
  });

  afterEach(async () => {
    await Promise.all(clients.splice(0).map((client) => client.disconnect()));
  });

  async function tokenOf(id: string, role: Role): Promise<string> {
    const tokens = app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
    return (await tokens.issue({ id, role })).accessToken;
  }

  /** A connected simulator that accepts every command. */
  async function connectRobots(...robotIds: string[]): Promise<RobotClient> {
    const client = await RobotClient.connect(channelUrl, await tokenOf(SIMULATOR_ID, 'SIMULATOR'));
    clients.push(client);
    client.answer = { result: 'ACCEPTED', reason: null };
    client.hello(...robotIds);
    // Connected once the channel routes a command to it.
    for (const robotId of robotIds) {
      await eventually(async () =>
        (await post(`robots/${robotId}/emergency-stop/reset`)).status === 200 ? true : undefined,
      );
    }
    client.commands.length = 0;
    return client;
  }

  async function post(path: string, body?: object, role: Role = 'FLEET_OPERATOR') {
    return request(app.getHttpServer())
      .post(`/api/v1/${path}`)
      .set('Authorization', `Bearer ${await tokenOf(OPERATOR_ID, role)}`)
      .send(body);
  }

  async function get(path: string) {
    return request(app.getHttpServer())
      .get(`/api/v1/${path}`)
      .set('Authorization', `Bearer ${await tokenOf(OPERATOR_ID, 'OBSERVER')}`);
  }

  const create = (robotId: string = R1) => post('missions', { robot_id: robotId, target: TARGET });
  const bodyOf = (response: { body: unknown }) => response.body as MissionBody;
  const detailOf = (response: { body: unknown }) => (response.body as { detail?: string }).detail;

  it('creates, runs and completes a mission', async () => {
    const robot = await connectRobots(R1);

    const created = await create();

    expect(created.status).toBe(201);
    const mission = bodyOf(created);
    expect(mission).toEqual({
      mission_id: expect.any(String) as string,
      robot_id: R1,
      target: TARGET,
      state: 'IN_PROGRESS',
      failure_reason: null,
      created_at: expect.stringMatching(/Z$/) as string,
      started_at: expect.stringMatching(/Z$/) as string,
      ended_at: null,
    });
    expect(created.headers.location).toBe(`/api/v1/missions/${mission.mission_id}`);
    expect(robot.commands).toMatchObject([
      { type: 'START_MISSION', mission_id: mission.mission_id, target: TARGET },
    ]);

    robot.send('mission_finished', {
      mission_id: mission.mission_id,
      robot_id: R1,
      outcome: 'COMPLETED',
      reason: null,
    });
    const done = await eventually(async () => {
      const current = bodyOf(await get(`missions/${mission.mission_id}`));
      return current.state === 'COMPLETED' ? current : undefined;
    });
    expect(done.ended_at).toEqual(expect.stringMatching(/Z$/));
  });

  it('refuses a mission while someone drives the robot, and says why', async () => {
    const robot = await connectRobots(R1);
    expect((await post(`robots/${R1}/manual-control`)).status).toBe(201);
    // What the real robot answers then: it decides, not the backend.
    robot.answer = { result: 'REJECTED', reason: 'manual_control_active' };

    const refused = await create();

    expect(refused.status).toBe(409);
    expect(detailOf(refused)).toContain('someone is driving it by hand');
    const [mission] = [...missions.rows.values()];
    expect(mission).toMatchObject({ state: 'FAILED', failureReason: 'manual_control_active' });
  });

  it('repairs a mission after a cut, from the hello of the next connection', async () => {
    const robot = await connectRobots(R1);
    const { mission_id } = bodyOf(await create());
    await robot.disconnect();

    const again = await RobotClient.connect(channelUrl, await tokenOf(SIMULATOR_ID, 'SIMULATOR'));
    clients.push(again);
    again.send('hello', {
      robots: [
        {
          robot_id: R1,
          emergency_stopped: false,
          active_mission_id: null,
          last_mission: { mission_id, outcome: 'FAILED', reason: 'low_battery' },
        },
      ],
    });

    const repaired = await eventually(async () => {
      const current = bodyOf(await get(`missions/${mission_id}`));
      return current.state === 'FAILED' ? current : undefined;
    });
    expect(repaired.failure_reason).toBe('low_battery');
  });

  it('closes a mission later when the database was down at its end', async () => {
    const robot = await connectRobots(R1);
    const { mission_id } = bodyOf(await create());
    missions.isDown = true;
    robot.send('mission_finished', {
      mission_id,
      robot_id: R1,
      outcome: 'COMPLETED',
      reason: null,
    });
    expect((await get(`missions/${mission_id}`)).status).toBe(503);

    missions.isDown = false;

    await eventually(() =>
      missions.rows.get(mission_id)?.state === 'COMPLETED' ? true : undefined,
    );
  });

  it('cancels a mission', async () => {
    const robot = await connectRobots(R1);
    const { mission_id } = bodyOf(await create());

    const cancelled = await post(`missions/${mission_id}/cancel`);

    expect(cancelled.status).toBe(200);
    expect(bodyOf(cancelled)).toMatchObject({ mission_id, state: 'CANCELLED' });
    expect(robot.commands.map((c) => c.type)).toEqual(['START_MISSION', 'CANCEL_MISSION']);
    const again = await post(`missions/${mission_id}/cancel`);
    expect(again.status).toBe(409);
    expect(detailOf(again)).toContain('already ended');
  });

  it('answers 504 to a cancellation without confirmation, 503 without a connection', async () => {
    const robot = await connectRobots(R1);
    const { mission_id } = bodyOf(await create());
    robot.answer = undefined;

    const unconfirmed = await post(`missions/${mission_id}/cancel`);
    expect(unconfirmed.status).toBe(504);
    expect(detailOf(unconfirmed)).toContain('may still be on its way');

    await robot.disconnect();
    const offline = await eventually(async () => {
      const response = await post(`missions/${mission_id}/cancel`);
      return response.status === 503 ? response : undefined;
    });
    expect(detailOf(offline)).toContain('not connected');
    expect(missions.rows.get(mission_id)?.state).toBe('IN_PROGRESS');
  });

  it('answers 201 ASSIGNED when the robot did not confirm', async () => {
    const robot = await connectRobots(R1);
    robot.answer = undefined;

    const response = await create();

    expect(response.status).toBe(201);
    expect(bodyOf(response)).toMatchObject({ state: 'ASSIGNED', started_at: null });
  });

  it("answers 409 with the robot's refusal, and keeps the failed mission in the history", async () => {
    const robot = await connectRobots(R1);
    robot.answer = { result: 'REJECTED', reason: 'outside_warehouse' };

    const response = await create();

    expect(response.status).toBe(409);
    expect(response.headers['content-type']).toMatch(/^application\/problem\+json/);
    expect(detailOf(response)).toContain('outside the warehouse');
    const { items } = (await get('missions')).body as { items: MissionBody[] };
    expect(items).toMatchObject([{ state: 'FAILED', failure_reason: 'outside_warehouse' }]);
  });

  it('does not start a mission that an emergency stop overtook', async () => {
    // Also proves that missions and the stop route share ONE control module: the stop is counted
    // in its memory (see src/wiring/robot-missions.ts).
    const robot = await connectRobots(R1);
    const storeCommand = commands.create.bind(commands);
    const slowStore = jest.spyOn(commands, 'create').mockImplementationOnce(async (record) => {
      expect((await post(`robots/${R1}/emergency-stop`)).status).toBe(200);
      await storeCommand(record);
    });

    const response = await create();
    slowStore.mockRestore();

    expect(response.status).toBe(409);
    expect(detailOf(response)).toContain('emergency stop');
    expect(robot.commands.map((c) => c.type)).toEqual(['EMERGENCY_STOP']);
    expect([...missions.rows.values()]).toMatchObject([
      { state: 'FAILED', failureReason: 'emergency_stop' },
    ]);
  });

  it('does not start a mission older than a stop, even when the stop was reset meanwhile', async () => {
    const robot = await connectRobots(R1);
    const storeMission = missions.create.bind(missions);
    const slowStore = jest.spyOn(missions, 'create').mockImplementationOnce(async (mission) => {
      expect((await post(`robots/${R1}/emergency-stop`)).status).toBe(200);
      expect((await post(`robots/${R1}/emergency-stop/reset`)).status).toBe(200);
      await storeMission(mission);
    });

    const response = await create();
    slowStore.mockRestore();

    expect(response.status).toBe(409);
    expect(detailOf(response)).toContain('emergency stop');
    expect(robot.commands.map((c) => c.type)).toEqual(['EMERGENCY_STOP', 'RESET_EMERGENCY_STOP']);
  });

  it('answers 409 when the robot is not ready or already on a mission', async () => {
    await connectRobots(R1);
    live.set(liveRobotKey(R1), { ...LIVE_HASH, battery_percentage: '24' });
    expect(detailOf(await create())).toContain('battery is too low');
    live.set(liveRobotKey(R1), LIVE_HASH);
    expect((await create()).status).toBe(201);

    const second = await create();

    expect(second.status).toBe(409);
    expect(detailOf(second)).toContain('already on a mission');
  });

  it('refuses a mission when nobody updates the live state, but still stops and drives the robot', async () => {
    const robot = await connectRobots(R1);
    // What a stopped telemetry worker leaves behind.
    live.set(liveRobotKey(R1), { ...LIVE_HASH, updated_at: '2026-12-28T09:59:50.000Z' });

    const refused = await create();

    expect(refused.status).toBe(409);
    expect(detailOf(refused)).toContain('it is not online');
    expect(robot.commands).toEqual([]);
    expect((await post(`robots/${R1}/emergency-stop`)).status).toBe(200);
    expect((await post(`robots/${R1}/emergency-stop/reset`)).status).toBe(200);
    expect((await post(`robots/${R1}/manual-control`)).status).toBe(201);
  });

  it('answers 503 when the robot is not connected, or a store is down', async () => {
    const offline = await create();
    expect(offline.status).toBe(503);
    expect(detailOf(offline)).toContain('not connected');

    redisIsDown = true;
    expect(detailOf(await create())).toContain('live state');

    redisIsDown = false;
    missions.isDown = true;
    expect(detailOf(await create())).toContain('database');
  });

  it('answers 404 for an unknown robot or mission', async () => {
    expect((await create('rbt-ghost')).status).toBe(404);
    const unknown = 'missions/0193b0a0-0000-7000-8000-0000000000ff';
    expect((await get(unknown)).status).toBe(404);
    expect((await post(`${unknown}/cancel`)).status).toBe(404);
  });

  it.each<[string, object]>([
    ['no target', { robot_id: R1 }],
    ['a list as target', { robot_id: R1, target: [] }],
    ['a missing coordinate', { robot_id: R1, target: { x_m: 1 } }],
    ['a text coordinate', { robot_id: R1, target: { x_m: '1', y_m: 2 } }],
    ['a bad robot id', { robot_id: 'robot 1', target: TARGET }],
    ['an unknown field', { robot_id: R1, target: { ...TARGET, z_m: 1 } }],
  ])('answers 400 to %s', async (_case, body) => {
    expect((await post('missions', body)).status).toBe(400);
  });

  it('answers 400 to an infinite coordinate', async () => {
    const response = await request(app.getHttpServer())
      .post('/api/v1/missions')
      .set('Authorization', `Bearer ${await tokenOf(OPERATOR_ID, 'ADMIN')}`)
      .set('Content-Type', 'application/json')
      .send(`{"robot_id":"${R1}","target":{"x_m":1e999,"y_m":0}}`);

    expect(response.status).toBe(400);
  });

  it('lists the newest first, by robot, with a limit', async () => {
    const robot = await connectRobots(R1, R2);
    robot.answer = { result: 'REJECTED', reason: 'low_battery' };
    for (const robotId of [R1, R2, R1]) {
      await create(robotId);
      // Two missions in the same millisecond have no order.
      await new Promise((resolve) => setTimeout(resolve, 5));
    }
    const robotsOf = async (query: string) =>
      ((await get(`missions${query}`)).body as { items: MissionBody[] }).items.map(
        (mission) => mission.robot_id,
      );

    expect(await robotsOf('')).toEqual([R1, R2, R1]);
    expect(await robotsOf(`?robot_id=${R2}`)).toEqual([R2]);
    expect(await robotsOf('?limit=2')).toEqual([R1, R2]);
    for (const query of ['?limit=0', '?limit=101', '?limit=x', '?robot_id=x', '?state=FAILED']) {
      expect((await get(`missions${query}`)).status).toBe(400);
    }
  });

  it('lets only ADMIN and FLEET_OPERATOR create and cancel', async () => {
    for (const role of ['OBSERVER', 'ROBOTICS_ENGINEER', 'MAINTENANCE_ENGINEER'] as const) {
      const body = { robot_id: R1, target: TARGET };
      expect((await post('missions', body, role)).status).toBe(403);
      const cancel = 'missions/0193b0a0-0000-7000-8000-0000000000ff/cancel';
      expect((await post(cancel, undefined, role)).status).toBe(403);
    }
    await request(app.getHttpServer()).get('/api/v1/missions').expect(401);
  });
});
