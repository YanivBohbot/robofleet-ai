// The robot command channel and the emergency stop API, in process: the real AppModule, guards and
// HTTP setup, a real `ws` client playing the simulator, and fakes for the stores. The Testcontainers
// suite (test/backend.int-spec.ts) covers the real database.
import { randomBytes } from 'node:crypto';
import type { AddressInfo } from 'node:net';

import { JwtService } from '@nestjs/jwt';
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
import type { User } from '../src/modules/auth/domain/user';
import { MAX_MESSAGE_BYTES } from '../src/modules/control/adapters/channel/robot-channel.gateway';
import { COMMAND_REPOSITORY, CONTROL_TIMEOUTS } from '../src/modules/control/application/ports';
import { RobotChannelService } from '../src/modules/control/application/robot-channel.service';
import { ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';
import { RobotClient, eventually } from './fakes/robot-client';
import { InMemoryCommandRepository, type StoredCommand } from './fakes/robot-control';

const [R1, R2, R3] = ['rbt-sim-amr-0001', 'rbt-sim-amr-0002', 'rbt-sim-amr-0003'] as const;
// Long enough for a robot that answers at once on a busy CI machine, short for the 504 tests.
const COMMAND_TIMEOUT_MS = 1_000;
const HELLO_TIMEOUT_MS = 1_000;

function user(id: string, email: string, role: Role): User {
  return { id, email, role, passwordHash: '$argon2id$never-used' };
}
const SIMULATOR = user(
  '11111111-1111-4111-8111-111111111111',
  'simulator@robofleet.local',
  'SIMULATOR',
);
const ADMIN = user('22222222-2222-4222-8222-222222222222', 'admin@robofleet.local', 'ADMIN');
const OPERATOR = user(
  '33333333-3333-4333-8333-333333333333',
  'fleet-operator@robofleet.local',
  'FLEET_OPERATOR',
);
const OBSERVER = user(
  '44444444-4444-4444-8444-444444444444',
  'observer@robofleet.local',
  'OBSERVER',
);

describe('robot command channel and emergency stop (e2e, real WebSocket)', () => {
  let app: NestExpressApplication;
  let channelUrl: string;
  const logs: string[] = [];
  const users = new Map([SIMULATOR, ADMIN, OPERATOR, OBSERVER].map((u) => [u.id, u]));
  const commands = new InMemoryCommandRepository();
  const registry = new InMemoryRobotRepository();
  const clients: RobotClient[] = [];

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'info';
    process.env.NODE_ENV = 'test';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');
    delete process.env.ROBOT_CHANNEL_EMAIL;
    for (const robotId of [R1, R2, R3]) {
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
        findById: (id: string) => Promise.resolve(users.get(id) ?? null),
        upsert: jest.fn(),
      })
      .overrideProvider(ROBOT_REPOSITORY)
      .useValue(registry)
      .overrideProvider(COMMAND_REPOSITORY)
      .useValue(commands)
      .overrideProvider(CONTROL_TIMEOUTS)
      .useValue({ commandMs: COMMAND_TIMEOUT_MS, helloMs: HELLO_TIMEOUT_MS, retryMs: 50 })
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
    app.get(RobotChannelService).setListener({
      robotsReported: () => Promise.resolve(),
      missionFinished: () => Promise.resolve(),
    });
  });

  afterEach(async () => {
    await Promise.all(clients.splice(0).map((client) => client.disconnect()));
  });

  async function tokenOf({ id, role }: User): Promise<string> {
    const tokens = app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
    return (await tokens.issue({ id, role })).accessToken;
  }

  async function connect(): Promise<RobotClient> {
    const client = await RobotClient.connect(channelUrl, await tokenOf(SIMULATOR));
    clients.push(client);
    return client;
  }

  /** Connects, says hello and waits until the backend has handled it. */
  async function connectRobots(...robotIds: string[]): Promise<RobotClient> {
    const client = await connect();
    await sayHello(client, ...robotIds);
    return client;
  }

  async function sayHello(client: RobotClient, ...robotIds: string[]): Promise<void> {
    logs.length = 0;
    client.hello(...robotIds);
    await eventually(() => logs.find((l) => l.includes('Robots connected to the command channel')));
  }

  async function post(path: string, caller: User = OPERATOR) {
    return request(app.getHttpServer())
      .post(`/api/v1/robots/${path}`)
      .set('Authorization', `Bearer ${await tokenOf(caller)}`);
  }

  /** The status of a stop that this client accepts. */
  async function stopAccepted(client: RobotClient): Promise<number> {
    client.answer = { result: 'ACCEPTED', reason: null };
    return (await stop(R1)).status;
  }

  const stop = (robotId: string, caller?: User) => post(`${robotId}/emergency-stop`, caller);

  function onlyRow(): StoredCommand | undefined {
    expect(commands.rows.size).toBe(1);
    return [...commands.rows.values()][0];
  }

  const detailOf = (response: { body: unknown }) => (response.body as { detail?: string }).detail;

  describe('opening the channel', () => {
    it.each<[string, () => Promise<Record<string, string>>, number]>([
      ['no token', () => Promise.resolve({}), 401],
      ['a bad token', () => Promise.resolve({ authorization: 'Bearer not-a-jwt' }), 401],
      ['another scheme', async () => ({ authorization: `Basic ${await tokenOf(SIMULATOR)}` }), 401],
      [
        'an expired token',
        async () => ({
          authorization: `Bearer ${await app
            .get(JwtService, { strict: false })
            .signAsync({ role: 'SIMULATOR' }, { subject: SIMULATOR.id, expiresIn: -10 })}`,
        }),
        401,
      ],
      [
        'the token of a deleted user',
        async () => ({
          authorization: `Bearer ${await tokenOf({ ...SIMULATOR, id: '99999999-9999-4999-8999-999999999999' })}`,
        }),
        401,
      ],
      ['an ADMIN', async () => ({ authorization: `Bearer ${await tokenOf(ADMIN)}` }), 403],
      ['an operator', async () => ({ authorization: `Bearer ${await tokenOf(OPERATOR)}` }), 403],
    ])('refuses %s before the upgrade', async (_case, headers, status) => {
      const refused = await RobotClient.refused(channelUrl, await headers());

      expect(refused).toEqual({ status, authenticate: status === 401 ? 'Bearer' : undefined });
    });

    it('refuses a token in the query string, and never logs a token', async () => {
      const token = await tokenOf(SIMULATOR);

      const inUrl = await RobotClient.refused(`${channelUrl}?token=${token}`, {});
      const other = await tokenOf(ADMIN);
      await RobotClient.refused(channelUrl, { authorization: `Bearer ${other}` });

      expect(inUrl.status).toBe(401);
      expect(logs.join('')).toContain('Robot channel connection refused');
      expect(logs.join('')).not.toContain(token);
      expect(logs.join('')).not.toContain(other);
    });

    it.each([
      ['a foreign Host', { host: 'evil.example' }, 'FOREIGN_HOST'],
      ['a cross-site page', { 'sec-fetch-site': 'cross-site' }, 'CROSS_SITE'],
      ['a foreign Origin', { origin: 'http://evil.example' }, 'CROSS_SITE'],
      ['the Origin "null"', { origin: 'null' }, 'CROSS_SITE'],
    ])('refuses %s, even with the token of the simulator', async (_case, headers, decision) => {
      const refused = await RobotClient.refused(channelUrl, {
        ...headers,
        authorization: `Bearer ${await tokenOf(SIMULATOR)}`,
      });

      expect(refused).toEqual({ status: 403, authenticate: undefined });
      const lines = logs.filter((l) => l.includes('Robot channel connection refused'));
      expect(lines).toHaveLength(1);
      expect(lines[0]).toContain(`"decision":"${decision}"`);
      expect(lines[0]).not.toContain('evil.example');
    });

    it('accepts the simulator service account', async () => {
      await expect(connectRobots(R1)).resolves.toBeInstanceOf(RobotClient);
    });

    it('accepts the largest valid hello: 1000 robots, longest ids, spaced JSON', async () => {
      const uuid = '0193b0a0-0000-7000-8000-0000000000aa';
      const robots = Array.from({ length: 1000 }, (_, index) => ({
        robot_id: `rbt-${String(index).padStart(40, '0')}`,
        emergency_stopped: false,
        active_mission_id: uuid,
        last_mission: { mission_id: uuid, outcome: 'CANCELLED', reason: 'emergency_stop' },
      }));
      // One space per line break: at least as large as Python's `json.dumps`.
      const text = JSON.stringify({ event: 'hello', data: { robots } }, null, 1);
      expect(text.length).toBeGreaterThan(256 * 1024);
      const client = await connect();

      client.sendText(text);

      const line = await eventually(() => logs.find((l) => l.includes('are not registered')));
      expect(line).toContain('"count":1000');
      await sayHello(client, R1);
      expect(await stopAccepted(client)).toBe(200);
    });

    it('closes a connection that never says hello', async () => {
      const client = await connect();

      expect(await client.closed()).toBe(1008);
    });

    it.each([
      ['text that is not JSON', 'hello?', 1008],
      ['an unknown event', '{"event":"move","data":{}}', 1008],
      ['an invalid hello', '{"event":"hello","data":{"robots":[]}}', 1008],
      ['a message over the size limit', 'x'.repeat(MAX_MESSAGE_BYTES + 1), 1009],
    ])('closes on %s', async (_case, text, code) => {
      const client = await connect();
      const closed = client.closed();

      client.sendText(text);

      expect(await closed).toBe(code);
    });
  });

  describe('POST /api/v1/robots/{robot_id}/emergency-stop', () => {
    it('answers 200 once the robot confirmed, and stores who asked', async () => {
      const robot = await connectRobots(R1);
      robot.answer = { result: 'ACCEPTED', reason: null };

      const response = await stop(R1);

      expect(response.status).toBe(200);
      const command = robot.commands[0];
      expect(response.body).toEqual({
        command_id: command?.command_id,
        robot_id: R1,
        result: 'ACCEPTED',
      });
      expect(command).toMatchObject({
        robot_id: R1,
        type: 'EMERGENCY_STOP',
        mission_id: null,
        target: null,
      });
      const row = await eventually(() => {
        const current = onlyRow();
        return current?.result === 'ACCEPTED' ? current : undefined;
      });
      expect(row).toMatchObject({ type: 'EMERGENCY_STOP', requestedBy: OPERATOR.id });
    });

    it('resets the stop with its own command', async () => {
      const robot = await connectRobots(R1);
      robot.answer = { result: 'ACCEPTED', reason: null };

      const response = await post(`${R1}/emergency-stop/reset`, ADMIN);

      expect(response.status).toBe(200);
      expect(robot.commands.map((c) => c.type)).toEqual(['RESET_EMERGENCY_STOP']);
    });

    it("answers 409 with the robot's reason when it rejects", async () => {
      const robot = await connectRobots(R1);
      robot.answer = { result: 'REJECTED', reason: 'unknown_robot' };

      const response = await stop(R1);

      expect(response.status).toBe(409);
      expect(response.headers['content-type']).toMatch(/^application\/problem\+json/);
      expect(detailOf(response)).toContain('unknown_robot');
    });

    it('answers 504 without a confirmation: the robot may still be moving', async () => {
      const robot = await connectRobots(R1);

      const response = await stop(R1);

      expect(response.status).toBe(504);
      expect(response.headers['content-type']).toMatch(/^application\/problem\+json/);
      expect(detailOf(response)).toContain('may still be moving');
      expect(robot.commands).toHaveLength(1);
      // An expected outcome, not a crash.
      expect(logs.join('')).not.toContain('Unhandled error');

      robot.answerCommand(robot.commands[0] as never, { result: 'ACCEPTED', reason: null });
      await eventually(() => (onlyRow()?.result === 'ACCEPTED' ? true : undefined));
    });

    it('answers 409 to a reset that a newer stop overtook, and does not send it', async () => {
      const robot = await connectRobots(R1);
      robot.answer = { result: 'ACCEPTED', reason: null };
      const create = commands.create.bind(commands);
      let overtakingStop: Awaited<ReturnType<typeof stop>> | undefined;
      const slowStore = jest.spyOn(commands, 'create').mockImplementationOnce(async (record) => {
        overtakingStop = await stop(R1);
        await create(record);
      });

      const reset = await post(`${R1}/emergency-stop/reset`);
      slowStore.mockRestore();

      expect(overtakingStop?.status).toBe(200);
      expect(reset.status).toBe(409);
      expect(detailOf(reset)).toContain('newer emergency stop');
      expect(robot.commands.map((c) => c.type)).toEqual(['EMERGENCY_STOP']);
    });

    it('answers 503 when the robot is not connected, 404 when unknown, 400 for a bad id', async () => {
      const offline = await stop(R1);
      expect(offline.status).toBe(503);
      expect(detailOf(offline)).toContain('not connected');
      expect((await stop('rbt-ghost')).status).toBe(404);
      expect((await stop('live')).status).toBe(400);
    });

    it.each(['down', 'hanging'] as const)(
      'still stops the robot when the database is %s; the reset is refused when it is down',
      async (database) => {
        const robot = await connectRobots(R1);
        robot.answer = { result: 'ACCEPTED', reason: null };
        commands.database = database;

        expect((await stop(R1)).status).toBe(200);

        if (database === 'down') {
          const reset = await post(`${R1}/emergency-stop/reset`);
          expect(reset.status).toBe(503);
          expect(detailOf(reset)).toContain('not sent');
          expect(robot.commands.map((c) => c.type)).toEqual(['EMERGENCY_STOP']);
          expect(logs.join('')).toContain('its audit row is missing');
        }
      },
    );

    it.each(['emergency-stop', 'emergency-stop/reset'])(
      'needs a token and an operator role (%s)',
      async (route) => {
        const path = `/api/v1/robots/${R1}/${route}`;
        await request(app.getHttpServer()).post(path).expect(401);

        expect((await post(`${R1}/${route}`, OBSERVER)).status).toBe(403);
        expect(commands.rows.size).toBe(0);
      },
    );
  });

  describe('several robots and connections', () => {
    it('routes each command to its robot on one shared connection', async () => {
      const simulator = await connectRobots(R1, R2);
      simulator.answer = { result: 'ACCEPTED', reason: null };

      const responses = await Promise.all([stop(R1), stop(R2)]);

      expect(responses.map((r) => r.status)).toEqual([200, 200]);
      expect(simulator.commands.map((c) => c.robot_id).sort()).toEqual([R1, R2]);
    });

    it('gives the robot to the connection that said hello last', async () => {
      const old = await connectRobots(R1);
      const current = await connectRobots(R1);
      current.answer = { result: 'ACCEPTED', reason: null };

      expect((await stop(R1)).status).toBe(200);
      expect(old.commands).toEqual([]);

      // The end of the old connection does not disconnect the robot.
      await old.disconnect();
      expect((await stop(R1)).status).toBe(200);
      await current.disconnect();
      await eventually(async () => ((await stop(R1)).status === 503 ? true : undefined));
    });

    it('still stops a robot while the listener fails, and tells the listener later', async () => {
      const channel = app.get(RobotChannelService);
      let databaseIsDown = true;
      let calls = 0;
      let finished = 0;
      channel.setListener({
        robotsReported: () => {
          calls += 1;
          return databaseIsDown ? Promise.reject(new Error('database is down')) : Promise.resolve();
        },
        missionFinished: () => {
          finished += 1;
          return Promise.resolve();
        },
      });
      const simulator = await connectRobots(R1);
      simulator.send('mission_finished', {
        mission_id: '0193b0a0-0000-7000-8000-0000000000aa',
        robot_id: R1,
        outcome: 'COMPLETED',
        reason: null,
      });
      await eventually(() => (calls >= 2 ? true : undefined));

      expect(await stopAccepted(simulator)).toBe(200);
      expect(finished).toBe(0);

      databaseIsDown = false;
      await eventually(() => (finished === 1 ? true : undefined));
    });

    it('accepts a repeated hello on the same connection, which removes no robot', async () => {
      const simulator = await connectRobots(R1, R2);
      simulator.answer = { result: 'ACCEPTED', reason: null };
      const reported: string[][] = [];
      const channel = app.get(RobotChannelService);
      channel.setListener({
        robotsReported: (robots) => {
          reported.push(robots.map((robot) => robot.robotId));
          return Promise.resolve();
        },
        missionFinished: () => Promise.resolve(),
      });

      await sayHello(simulator, R2);
      await sayHello(simulator, R3);

      expect(reported).toEqual([[R2], [R3]]);
      for (const robotId of [R1, R2, R3]) {
        expect((await stop(robotId)).status).toBe(200);
      }
    });
  });
});
