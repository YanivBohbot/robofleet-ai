// In-process HTTP tests of the robot registry through the real AppModule, HTTP setup and global
// guards. The robot repository is the in-memory fake (test/fakes); PostgreSQL, Redis and the user
// repository are fakes as in auth.e2e-spec.ts. test/backend.int-spec.ts covers the Prisma adapter.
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
import { CLOCK, ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import { CAPABILITIES } from '../src/modules/fleet/domain/robot';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';

const PROBLEM_JSON = /^application\/problem\+json/;
const NOW = new Date('2026-12-07T10:00:00.000Z');

const AMR_1 = {
  serial_number: 'SIM-AMR-0001',
  model: 'sim-amr-v1',
  site_id: 'warehouse-1',
  capabilities: ['navigate', 'transport'],
};

/** openapi `Robot`: required and optional properties, in no particular order. */
const ROBOT_KEYS = [
  'capabilities',
  'firmware_version',
  'lifecycle_state',
  'model',
  'registered_at',
  'robot_id',
  'serial_number',
  'site_id',
  'software_version',
];

interface Problem {
  status: number;
  title: string;
  detail?: string;
  instance: string;
  errors?: { field?: string; message: string }[];
}

describe('robot registry (e2e, in-memory repository, real guards)', () => {
  let app: NestExpressApplication;
  const robots = new InMemoryRobotRepository();
  const tokens = new Map<Role, string>();

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'silent';
    process.env.NODE_ENV = 'test';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');

    const moduleRef = await Test.createTestingModule({ imports: [AppModule.forRoot()] })
      .overrideProvider(PG_POOL)
      .useValue({ query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn() })
      .overrideProvider(REDIS_CLIENT)
      .useValue({ ping: jest.fn().mockResolvedValue('PONG'), isOpen: false, destroy: jest.fn() })
      .overrideProvider(USER_REPOSITORY)
      .useValue({ findByEmail: jest.fn().mockResolvedValue(null), upsert: jest.fn() })
      .overrideProvider(ROBOT_REPOSITORY)
      .useValue(robots)
      .overrideProvider(CLOCK)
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
    robots.robots.clear();
    robots.beforeCreate = undefined;
  });

  const auth = (role: Role) => `Bearer ${tokens.get(role) ?? ''}`;
  const register = (body: object, role: Role = 'ADMIN') =>
    request(app.getHttpServer()).post('/api/v1/robots').set('Authorization', auth(role)).send(body);
  const get = (path: string, role: Role = 'OBSERVER') =>
    request(app.getHttpServer()).get(`/api/v1/robots${path}`).set('Authorization', auth(role));

  describe('POST /api/v1/robots', () => {
    it('registers a new robot: 201, Location, and an openapi Robot body', async () => {
      const res = await register({ ...AMR_1, software_version: '1.2.0' })
        .expect(201)
        .expect('Content-Type', /^application\/json/)
        .expect('Location', '/api/v1/robots/rbt-sim-amr-0001');

      const body = res.body as Record<string, unknown>;
      expect(Object.keys(body).sort()).toEqual(ROBOT_KEYS);
      expect(body).toEqual({
        robot_id: 'rbt-sim-amr-0001',
        serial_number: 'SIM-AMR-0001',
        model: 'sim-amr-v1',
        site_id: 'warehouse-1',
        capabilities: ['navigate', 'transport'],
        firmware_version: null,
        software_version: '1.2.0',
        lifecycle_state: 'ACTIVE',
        registered_at: '2026-12-07T10:00:00.000Z',
      });
    });

    it('answers an identical re-registration with 200 and the same robot (idempotent)', async () => {
      const first = await register(AMR_1).expect(201);

      const again = await register({ ...AMR_1, capabilities: ['transport', 'navigate'] }).expect(
        200,
      );

      expect(again.body).toEqual(first.body);
      expect(again.headers.location).toBeUndefined();
      expect(robots.robots.size).toBe(1);
    });

    it.each([
      ['a different model', { model: 'sim-amr-v2' }, 'model'],
      ['a different site', { site_id: 'warehouse-2' }, 'site_id'],
      ['a different capability set', { capabilities: ['navigate'] }, 'capabilities'],
      ['a version where none was registered', { firmware_version: '0.9' }, 'firmware_version'],
      ['a serial that differs only by case', { serial_number: 'sim-amr-0001' }, 'serial_number'],
    ])('answers 409 problem details for %s', async (_case, change, field) => {
      await register(AMR_1).expect(201);

      const res = await register({ ...AMR_1, ...change })
        .expect(409)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        status: 409,
        title: 'Conflict',
        instance: '/api/v1/robots',
        errors: [{ field, message: 'differs from the registered robot' }],
      });
      expect((res.body as Problem).detail).toContain('rbt-sim-amr-0001');
    });

    it('answers 409 when a registered version is omitted', async () => {
      await register({ ...AMR_1, software_version: '1.2' }).expect(201);

      await register(AMR_1).expect(409);
    });

    it('answers 200 when it loses a concurrent registration to an identical robot', async () => {
      // The competing insert lands between this request's read and its own insert.
      robots.beforeCreate = () => {
        robots.beforeCreate = undefined;
        void robots.create({
          serialNumber: 'SIM-AMR-0001',
          model: 'sim-amr-v1',
          siteId: 'warehouse-1',
          capabilities: ['transport', 'navigate'],
          firmwareVersion: null,
          softwareVersion: null,
          robotId: 'rbt-sim-amr-0001',
          lifecycleState: 'ACTIVE',
          registeredAt: new Date('2026-12-07T09:59:59.000Z'),
        });
      };

      const res = await register(AMR_1).expect(200);

      expect(res.body).toMatchObject({ registered_at: '2026-12-07T09:59:59.000Z' });
    });

    it.each(['FLEET_OPERATOR', 'ROBOTICS_ENGINEER', 'MAINTENANCE_ENGINEER', 'OBSERVER'] as const)(
      'denies %s with 403 problem details (only ADMIN registers)',
      async (role) => {
        const res = await register(AMR_1, role).expect(403).expect('Content-Type', PROBLEM_JSON);

        expect(res.body).toMatchObject({ status: 403, instance: '/api/v1/robots' });
        expect(robots.robots.size).toBe(0);
      },
    );

    it('answers 401 without a token', async () => {
      await request(app.getHttpServer())
        .post('/api/v1/robots')
        .send(AMR_1)
        .expect(401)
        .expect('Content-Type', PROBLEM_JSON);
    });

    it.each([
      ['an unknown field', { ...AMR_1, robot_id: 'rbt-x' }, 'robot_id'],
      ['an unknown capability', { ...AMR_1, capabilities: ['navigate', 'fly'] }, 'capabilities'],
      [
        'a duplicated capability',
        { ...AMR_1, capabilities: ['navigate', 'navigate'] },
        'capabilities',
      ],
      [
        'capabilities that are not an array',
        { ...AMR_1, capabilities: 'navigate' },
        'capabilities',
      ],
      ['a serial with an underscore', { ...AMR_1, serial_number: 'SIM_AMR_0001' }, 'serial_number'],
      ['a 41-character serial', { ...AMR_1, serial_number: 'A'.repeat(41) }, 'serial_number'],
      ['an empty serial', { ...AMR_1, serial_number: '' }, 'serial_number'],
      [
        'a missing model',
        { serial_number: 'SIM-AMR-0001', site_id: 'w', capabilities: [] },
        'model',
      ],
      ['a 65-character site_id', { ...AMR_1, site_id: 'w'.repeat(65) }, 'site_id'],
      ['a null firmware_version', { ...AMR_1, firmware_version: null }, 'firmware_version'],
      [
        'a 33-character software_version',
        { ...AMR_1, software_version: 'v'.repeat(33) },
        'software_version',
      ],
      ['a NUL in model', { ...AMR_1, model: 'sim\u0000amr' }, 'model'],
      ['a lone surrogate in model', { ...AMR_1, model: 'sim-\ud800' }, 'model'],
      ['a newline in site_id', { ...AMR_1, site_id: 'warehouse\n1' }, 'site_id'],
      ['a space in site_id', { ...AMR_1, site_id: 'warehouse 1' }, 'site_id'],
      ['an empty firmware_version', { ...AMR_1, firmware_version: '' }, 'firmware_version'],
      ['a NUL in software_version', { ...AMR_1, software_version: '1\u0000' }, 'software_version'],
    ])('rejects %s with 400 and errors [{ field, message }]', async (_case, body, field) => {
      const res = await register(body).expect(400).expect('Content-Type', PROBLEM_JSON);

      const problem = res.body as Problem;
      expect(problem).toMatchObject({ status: 400, detail: 'The request is invalid.' });
      expect(problem.errors?.length).toBeGreaterThan(0);
      for (const error of problem.errors ?? []) {
        expect(Object.keys(error).sort()).toEqual(['field', 'message']);
      }
      expect(problem.errors?.map((e) => e.field)).toContain(field);
      expect(robots.robots.size).toBe(0);
    });

    it('accepts an empty capability list (the contract sets no minimum)', async () => {
      await register({ ...AMR_1, capabilities: [] }).expect(201);
    });

    it('rejects a huge capabilities array with 400 (robot.dto.spec.ts bounds the CPU cost)', async () => {
      // 12,000 distinct strings: about 97 KB of JSON, under the 100 KB body limit.
      const capabilities = Array.from({ length: 12_000 }, (_, i) => `c${String(i)}`);

      const res = await register({ ...AMR_1, capabilities }).expect(400);

      const errors = (res.body as Problem).errors ?? [];
      expect(errors.map((e) => e.field)).toContain('capabilities');
      expect(errors.length).toBeLessThan(10);
    });

    it('rejects more capabilities than exist, even when each one is valid', async () => {
      const res = await register({ ...AMR_1, capabilities: [...CAPABILITIES, 'navigate'] }).expect(
        400,
      );

      expect((res.body as Problem).errors?.map((e) => e.field)).toContain('capabilities');
    });

    it('never echoes an unknown key: odd keys become "(unknown field)", the message is fixed', async () => {
      const res = await register({ ...AMR_1, '<img src=x>': 1, robot_id: 'rbt-x' }).expect(400);

      expect((res.body as Problem).errors).toEqual(
        expect.arrayContaining([
          { field: '(unknown field)', message: 'This field is not allowed.' },
          { field: 'robot_id', message: 'This field is not allowed.' },
        ]),
      );
      expect(JSON.stringify(res.body)).not.toContain('<img');
    });
  });

  describe('GET /api/v1/robots', () => {
    beforeEach(async () => {
      for (const n of [3, 1, 5, 2, 4]) {
        await register({
          ...AMR_1,
          serial_number: `SIM-AMR-000${String(n)}`,
          site_id: n <= 2 ? 'warehouse-1' : 'warehouse-2',
          model: n === 5 ? 'sim-amr-v2' : 'sim-amr-v1',
        }).expect(201);
      }
    });

    const ids = (body: unknown) =>
      (body as { items: { robot_id: string }[] }).items.map((r) => r.robot_id);

    it('lists every robot in robot_id order with next_cursor null (default limit 50)', async () => {
      const res = await get('').expect(200);

      expect(ids(res.body)).toEqual([1, 2, 3, 4, 5].map((n) => `rbt-sim-amr-000${String(n)}`));
      expect(res.body).toMatchObject({ next_cursor: null });
      const first = (res.body as { items: Record<string, unknown>[] }).items[0];
      expect(Object.keys(first ?? {}).sort()).toEqual(ROBOT_KEYS);
    });

    it('chains pages through next_cursor (limit given as a query string)', async () => {
      const seen: string[] = [];
      let cursor: string | null = null;
      let pages = 0;
      do {
        const query: Record<string, string> =
          cursor === null ? { limit: '2' } : { limit: '2', cursor };
        const res = await get('').query(query).expect(200);
        const page = res.body as { next_cursor: string | null };
        seen.push(...ids(res.body));
        cursor = page.next_cursor;
        pages += 1;
      } while (cursor !== null && pages < 10);

      expect(pages).toBe(3);
      expect(seen).toEqual([1, 2, 3, 4, 5].map((n) => `rbt-sim-amr-000${String(n)}`));
    });

    it('filters by site_id and by model', async () => {
      expect(ids((await get('').query({ site_id: 'warehouse-1' }).expect(200)).body)).toEqual([
        'rbt-sim-amr-0001',
        'rbt-sim-amr-0002',
      ]);
      expect(ids((await get('').query({ model: 'sim-amr-v2' }).expect(200)).body)).toEqual([
        'rbt-sim-amr-0005',
      ]);
      expect(
        ids(
          (await get('').query({ site_id: 'warehouse-2', model: 'sim-amr-v1' }).expect(200)).body,
        ),
      ).toEqual(['rbt-sim-amr-0003', 'rbt-sim-amr-0004']);
    });

    it('rejects a malformed cursor with 400 on the cursor field', async () => {
      const res = await get('')
        .query({ cursor: 'not a cursor!' })
        .expect(400)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({ status: 400, errors: [{ field: 'cursor' }] });
    });

    it.each(['0', '201', 'abc', '2.5'])(
      'rejects limit=%s with 400 on the limit field',
      async (limit) => {
        const res = await get('').query({ limit }).expect(400);

        expect((res.body as Problem).errors?.map((e) => e.field)).toContain('limit');
      },
    );

    it('rejects an unknown query parameter with 400, without echoing an odd key', async () => {
      await get('').query({ page: '2' }).expect(400);

      const res = await get('?a%20b%00=1').expect(400);
      expect((res.body as Problem).errors).toEqual([
        { field: '(unknown field)', message: 'This field is not allowed.' },
      ]);
    });

    it.each([
      ['site_id=%00', 'site_id'],
      ['site_id=warehouse%0A1', 'site_id'],
      ['model=%00', 'model'],
      ['model=sim%20amr', 'model'],
      [`site_id=${'s'.repeat(65)}`, 'site_id'],
    ])('rejects the filter ?%s with 400, never 500', async (query, field) => {
      const res = await get(`?${query}`).expect(400).expect('Content-Type', PROBLEM_JSON);

      expect((res.body as Problem).errors?.map((e) => e.field)).toContain(field);
    });

    it.each([...ALL_ROLES])('is open to %s', async (role) => {
      await get('', role).expect(200);
    });

    it('answers 401 without a token', async () => {
      await request(app.getHttpServer()).get('/api/v1/robots').expect(401);
    });
  });

  describe('GET /api/v1/robots/{robot_id}', () => {
    it.each([...ALL_ROLES])('returns the robot to %s', async (role) => {
      const created = await register(AMR_1).expect(201);

      const res = await get('/rbt-sim-amr-0001', role).expect(200);

      expect(res.body).toEqual(created.body);
    });

    it('answers an unknown robot_id with 404 problem details', async () => {
      const res = await get('/rbt-unknown-1').expect(404).expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        status: 404,
        title: 'Not Found',
        detail: 'Robot rbt-unknown-1 is not registered.',
        instance: '/api/v1/robots/rbt-unknown-1',
      });
    });

    it.each(['RBT-SIM-AMR-0001', 'rbt-sim_amr', 'robot-1', `rbt-${'a'.repeat(41)}`])(
      'rejects the malformed robot_id %s with 400 on the robot_id field',
      async (robotId) => {
        const res = await get(`/${robotId}`).expect(400).expect('Content-Type', PROBLEM_JSON);

        expect(res.body).toMatchObject({ status: 400, errors: [{ field: 'robot_id' }] });
      },
    );

    it('answers 401 without a token', async () => {
      await request(app.getHttpServer()).get('/api/v1/robots/rbt-sim-amr-0001').expect(401);
    });
  });
});
