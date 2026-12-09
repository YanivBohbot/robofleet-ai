// In-process HTTP tests of the live robot state API through the real AppModule, HTTP setup, global
// guards, fleet registry and live-state reader (with its contract validation). The fakes sit at
// the store boundaries: the robot repository is in memory, and the Redis pipeline returns hashes
// from a map (the test plays the telemetry worker). test/backend.int-spec.ts covers real Redis.
import { randomBytes } from 'node:crypto';

import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import request from 'supertest';

import { AppModule } from '../src/app.module';
import { configureApp } from '../src/bootstrap';
import { ALL_ROLES } from '../src/common/auth/auth.decorators';
import type { Role } from '../src/common/auth/roles';
import { PG_POOL } from '../src/infrastructure/postgres/postgres.module';
import { REDIS_CLIENT } from '../src/infrastructure/redis/redis.module';
import {
  ACCESS_TOKEN_SERVICE,
  USER_REPOSITORY,
  type AccessTokenService,
} from '../src/modules/auth/application/ports';
import { ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import type { Robot } from '../src/modules/fleet/domain/robot';
import {
  LIVE_HASH_PIPELINE,
  type HashPipeline,
} from '../src/modules/live-state/adapters/redis-live-state.reader';
import { LIVE_STATE_CLOCK } from '../src/modules/live-state/application/ports';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';

const PROBLEM_JSON = /^application\/problem\+json/;
const NOW = new Date('2026-12-09T10:00:00.000Z');

type LogLine = Record<string, unknown>;

/** openapi `RobotLiveState`: every property, always present (null when unknown). */
const LIVE_STATE_KEYS = [
  'battery_percentage',
  'charging',
  'connectivity',
  'last_seen_at',
  'mission_id',
  'mission_progress_percent',
  'operational_status',
  'pose',
  'robot_id',
  'temperature_c',
];

const FULL_HASH = {
  connectivity: 'ONLINE',
  operational_status: 'EXECUTING_MISSION',
  x_m: '12.4',
  y_m: '3.75',
  yaw_rad: '-1.2e-05',
  battery_percentage: '76.5',
  charging: 'false',
  temperature_c: '41.2',
  mission_id: '0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d',
  mission_progress_percent: '42',
  last_seen_at: '2026-12-09T09:59:59.250Z',
  last_sequence: '1842',
  updated_at: '2026-12-09T09:59:59.262Z',
};

const UNKNOWN_STATE = {
  connectivity: 'UNKNOWN',
  operational_status: null,
  pose: null,
  battery_percentage: null,
  charging: null,
  temperature_c: null,
  mission_id: null,
  mission_progress_percent: null,
  last_seen_at: null,
};

function robot(serial: string, siteId: string): Robot {
  return {
    robotId: `rbt-${serial.toLowerCase()}`,
    serialNumber: serial,
    model: 'sim-amr-v1',
    siteId,
    capabilities: ['navigate'],
    firmwareVersion: null,
    softwareVersion: null,
    lifecycleState: 'ACTIVE',
    registeredAt: new Date('2026-12-07T10:00:00.000Z'),
  };
}

describe('live robot state API (e2e, in-memory registry and Redis replies, real guards)', () => {
  let app: NestExpressApplication;
  const logs: LogLine[] = [];
  const robots = new InMemoryRobotRepository();
  /** Redis as the test sets it: key -> hash (or an Error for a refused command). */
  const redis = new Map<string, unknown>();
  let pipelineFailure: Error | undefined;
  const pipelineCalls: (readonly string[])[] = [];
  const pipeline: HashPipeline = (keys) => {
    pipelineCalls.push(keys);
    if (pipelineFailure !== undefined) {
      return Promise.reject(pipelineFailure);
    }
    return Promise.resolve(keys.map((key) => redis.get(key) ?? {}));
  };
  const tokens = new Map<Role, string>();

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'info';
    process.env.NODE_ENV = 'test';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');

    const moduleRef = await Test.createTestingModule({
      imports: [
        AppModule.forRoot({
          logDestination: { write: (line: string) => logs.push(JSON.parse(line) as LogLine) },
        }),
      ],
    })
      .overrideProvider(PG_POOL)
      .useValue({ query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn() })
      .overrideProvider(REDIS_CLIENT)
      .useValue({ ping: jest.fn().mockResolvedValue('PONG'), isOpen: false, destroy: jest.fn() })
      .overrideProvider(USER_REPOSITORY)
      .useValue({ findByEmail: jest.fn().mockResolvedValue(null), upsert: jest.fn() })
      .overrideProvider(ROBOT_REPOSITORY)
      .useValue(robots)
      .overrideProvider(LIVE_HASH_PIPELINE)
      .useValue(pipeline)
      .overrideProvider(LIVE_STATE_CLOCK)
      .useValue(() => NOW)
      .compile();
    // Nest declares its options as a class, but documents (and only reads) plain object literals.
    // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
    app = moduleRef.createNestApplication<NestExpressApplication>({ bufferLogs: true });
    configureApp(app);
    await app.init();

    const tokenService = app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
    for (const role of ALL_ROLES) {
      tokens.set(role, (await tokenService.issue({ id: `user-${role}`, role })).accessToken);
    }
  });

  afterAll(async () => {
    await app.close();
  });

  beforeEach(() => {
    logs.length = 0;
    robots.robots.clear();
    redis.clear();
    pipelineFailure = undefined;
    pipelineCalls.length = 0;
    for (const r of [
      robot('SIM-AMR-0001', 'warehouse-1'),
      robot('SIM-AMR-0002', 'warehouse-1'),
      robot('OTHER-0001', 'warehouse-2'),
    ]) {
      robots.robots.set(r.robotId, r);
    }
    redis.set('live:v1:robot:rbt-sim-amr-0001', FULL_HASH);
    // The worker wrote a hash for a robot the registry does not know: never returned.
    redis.set('live:v1:robot:rbt-ghost-1', FULL_HASH);
  });

  const auth = (role: Role) => `Bearer ${tokens.get(role) ?? ''}`;
  const get = (path: string, role: Role = 'OBSERVER') =>
    request(app.getHttpServer()).get(`/api/v1/robots${path}`).set('Authorization', auth(role));

  describe('GET /api/v1/robots/live', () => {
    it('answers 401 problem details without a token', async () => {
      await request(app.getHttpServer())
        .get('/api/v1/robots/live')
        .expect(401)
        .expect('Content-Type', PROBLEM_JSON);
    });

    it('is the live route, not GET /robots/{robot_id} with robot_id "live" (route order)', async () => {
      const res = await get('/live').expect(200);

      expect(res.body).toHaveProperty('generated_at');
    });

    it('returns every registered robot (UNKNOWN without a hash), in robot_id order, never an unregistered one', async () => {
      const res = await get('/live')
        .expect(200)
        .expect('Content-Type', /^application\/json/);

      const body = res.body as { items: Record<string, unknown>[]; generated_at: string };
      expect(Object.keys(body).sort()).toEqual(['generated_at', 'items']);
      expect(body.generated_at).toBe('2026-12-09T10:00:00.000Z');
      expect(body.items).toEqual([
        { robot_id: 'rbt-other-0001', ...UNKNOWN_STATE },
        {
          robot_id: 'rbt-sim-amr-0001',
          connectivity: 'ONLINE',
          operational_status: 'EXECUTING_MISSION',
          pose: { frame_id: 'map', x_m: 12.4, y_m: 3.75, yaw_rad: -0.000012 },
          battery_percentage: 76.5,
          charging: false,
          temperature_c: 41.2,
          mission_id: '0193a7c4-2222-7b3a-9c4d-5e6f7a8b9c0d',
          mission_progress_percent: 42,
          last_seen_at: '2026-12-09T09:59:59.250Z',
        },
        { robot_id: 'rbt-sim-amr-0002', ...UNKNOWN_STATE },
      ]);
      for (const item of body.items) {
        expect(Object.keys(item).sort()).toEqual(LIVE_STATE_KEYS);
      }
      // One pipeline for the whole snapshot.
      expect(pipelineCalls).toEqual([
        [
          'live:v1:robot:rbt-other-0001',
          'live:v1:robot:rbt-sim-amr-0001',
          'live:v1:robot:rbt-sim-amr-0002',
        ],
      ]);
    });

    it('filters by site_id', async () => {
      const res = await get('/live?site_id=warehouse-2').expect(200);

      expect((res.body as { items: { robot_id: string }[] }).items.map((i) => i.robot_id)).toEqual([
        'rbt-other-0001',
      ]);
    });

    it('returns an empty list for a site without robots, without calling Redis', async () => {
      const res = await get('/live?site_id=empty-site').expect(200);

      expect(res.body).toEqual({ items: [], generated_at: '2026-12-09T10:00:00.000Z' });
      expect(pipelineCalls).toEqual([]);
    });

    it.each([
      ['a NUL character', 'site_id=%00'],
      ['a space', 'site_id=ware%20house'],
      ['a value over 64 characters', `site_id=${'a'.repeat(65)}`],
      ['an unknown parameter', 'limit=5'],
    ])('answers 400 problem details for %s', async (_case, query) => {
      const res = await get(`/live?${query}`).expect(400).expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({ status: 400, errors: [expect.any(Object)] });
    });

    it('reports a robot with an invalid hash as UNKNOWN and logs a warning without the values', async () => {
      redis.set('live:v1:robot:rbt-sim-amr-0002', {
        ...FULL_HASH,
        battery_percentage: 'NaN',
        mission_id: 'not-a-uuid-leak',
      });

      const res = await get('/live?site_id=warehouse-1')
        .set('x-correlation-id', 'live-bad-hash')
        .expect(200);

      const items = (res.body as { items: Record<string, unknown>[] }).items;
      expect(items.map((i) => [i.robot_id, i.connectivity])).toEqual([
        ['rbt-sim-amr-0001', 'ONLINE'],
        ['rbt-sim-amr-0002', 'UNKNOWN'],
      ]);
      const warning = logs.find((l) => l.robot_id === 'rbt-sim-amr-0002');
      expect(warning).toMatchObject({
        level: 40,
        correlation_id: 'live-bad-hash',
        problems: ['battery_percentage: pattern', 'mission_id: pattern'],
      });
      expect(JSON.stringify(logs)).not.toContain('not-a-uuid-leak');
    });

    it('answers 503 problem details when Redis is unavailable, hiding the driver error', async () => {
      pipelineFailure = new Error('connect ECONNREFUSED 10.1.2.3:6379 secret-host');

      const res = await get('/live')
        .set('x-correlation-id', 'live-503')
        .expect(503)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toEqual({
        type: 'about:blank',
        title: 'Service Unavailable',
        status: 503,
        instance: '/api/v1/robots/live',
        correlation_id: 'live-503',
      });
      const warning = logs.find((l) => l.msg === 'Live state store unavailable');
      expect(warning).toMatchObject({ level: 40, correlation_id: 'live-503' });
    });

    it('lets every role read', async () => {
      for (const role of ALL_ROLES) {
        const res = await get('/live', role);
        expect({ role, status: res.status }).toEqual({ role, status: 200 });
      }
    });
  });

  describe('GET /api/v1/robots/{robot_id}/live', () => {
    it('answers 401 problem details without a token', async () => {
      await request(app.getHttpServer())
        .get('/api/v1/robots/rbt-sim-amr-0001/live')
        .expect(401)
        .expect('Content-Type', PROBLEM_JSON);
    });

    it('returns the live state of a registered robot', async () => {
      const res = await get('/rbt-sim-amr-0001/live').expect(200);

      expect(Object.keys(res.body as object).sort()).toEqual(LIVE_STATE_KEYS);
      expect(res.body).toMatchObject({
        robot_id: 'rbt-sim-amr-0001',
        connectivity: 'ONLINE',
        pose: { frame_id: 'map', x_m: 12.4, y_m: 3.75, yaw_rad: -0.000012 },
        charging: false,
        last_seen_at: '2026-12-09T09:59:59.250Z',
      });
      expect(pipelineCalls).toEqual([['live:v1:robot:rbt-sim-amr-0001']]);
    });

    it('returns UNKNOWN for a registered robot without a hash', async () => {
      const res = await get('/rbt-sim-amr-0002/live').expect(200);

      expect(res.body).toEqual({ robot_id: 'rbt-sim-amr-0002', ...UNKNOWN_STATE });
    });

    it('answers 404 problem details for an unregistered robot, even if a hash exists', async () => {
      const res = await get('/rbt-ghost-1/live').expect(404).expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        status: 404,
        detail: 'Robot rbt-ghost-1 is not registered.',
        instance: '/api/v1/robots/rbt-ghost-1/live',
      });
      expect(pipelineCalls).toEqual([]);
    });

    it.each([['RBT-UPPER'], ['robot-1'], ['rbt-'], [`rbt-${'a'.repeat(41)}`], ['rbt-a%00']])(
      'answers 400 problem details for the robot_id %j',
      async (robotId) => {
        const res = await get(`/${robotId}/live`).expect(400).expect('Content-Type', PROBLEM_JSON);

        expect(res.body).toMatchObject({ errors: [{ field: 'robot_id' }] });
      },
    );

    it('answers 503 problem details when Redis is unavailable', async () => {
      pipelineFailure = new Error('socket closed');

      const res = await get('/rbt-sim-amr-0001/live').expect(503);

      expect(JSON.stringify(res.body)).not.toContain('socket closed');
    });
  });
});
