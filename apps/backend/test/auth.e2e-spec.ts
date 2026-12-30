// In-process HTTP tests of login, GET /auth/me, the global guards and the login rate limit, through the real
// AppModule and HTTP setup. The user and robot repositories are in-memory fakes (no database);
// PostgreSQL and Redis are fakes as in app.e2e-spec.ts. Real argon2 and real JWTs. The guards are
// exercised on the real POST /api/v1/robots (ADMIN only); fleet.e2e-spec.ts covers the registry.
//
// The login throttle allows 5 requests per minute per client IP, and every test client here is
// 127.0.0.1. Each describe block that calls login gets its own app (its own in-memory throttler
// storage) and stays within 5 login calls, so no budget leaks between tests.
import { randomBytes } from 'node:crypto';

import { Controller, Get } from '@nestjs/common';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import request from 'supertest';

import { AppModule } from '../src/app.module';
import { configureApp } from '../src/bootstrap';
import { Roles } from '../src/common/auth/auth.decorators';
import type { Role } from '../src/common/auth/roles';
import { PG_POOL } from '../src/infrastructure/postgres/postgres.module';
import { REDIS_CLIENT } from '../src/infrastructure/redis/redis.module';
import { Argon2PasswordHasher } from '../src/modules/auth/adapters/argon2-password-hasher';
import {
  ACCESS_TOKEN_SERVICE,
  USER_REPOSITORY,
  type AccessTokenService,
  type UserRepository,
} from '../src/modules/auth/application/ports';
import type { User } from '../src/modules/auth/domain/user';
import { ROBOT_REPOSITORY } from '../src/modules/fleet/application/ports';
import { InMemoryRobotRepository } from './fakes/in-memory-robot.repository';

const PROBLEM_JSON = /^application\/problem\+json/;
const ADMIN_PASSWORD = 'admin-password-e2e';
const OBSERVER_PASSWORD = 'observer-password-e2e';

/** A valid RegisterRobotRequest (openapi); each call that must create a robot uses a new serial. */
function robotBody(serial: string) {
  return { serial_number: serial, model: 'sim-amr-v1', site_id: 'warehouse-1', capabilities: [] };
}

/** Declared only in this test, never in src: a route without @Roles must be denied (fail closed). */
@Controller('fail-closed-probe')
class FailClosedProbeController {
  @Get('undeclared')
  undeclared(): { leaked: true } {
    return { leaked: true };
  }

  /** Control: the same controller with a declared role is reachable. */
  @Roles('ADMIN')
  @Get('declared')
  declared(): { ok: true } {
    return { ok: true };
  }
}

type LogLine = Record<string, unknown>;

interface TestApp {
  app: NestExpressApplication;
  logs: LogLine[];
  /** The fake repository's functions, as plain mocks (assertable without method binding). */
  users: { findByEmail: jest.Mock; findById: jest.Mock; upsert: jest.Mock };
}

let seededUsers: User[] = [];

async function createApp(): Promise<TestApp> {
  process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
  process.env.REDIS_URL = 'redis://127.0.0.1:6379';
  process.env.REDIS_PASSWORD = 'test-only';
  process.env.LOG_LEVEL = 'info';
  process.env.NODE_ENV = 'test';
  // `test` is not development: a published example secret would be refused. Random per run.
  process.env.JWT_SECRET = randomBytes(32).toString('hex');

  const logs: LogLine[] = [];
  const users: TestApp['users'] & UserRepository = {
    findByEmail: jest.fn((email: string) =>
      Promise.resolve(seededUsers.find((u) => u.email === email) ?? null),
    ),
    findById: jest.fn((id: string) =>
      Promise.resolve(seededUsers.find((u) => u.id === id) ?? null),
    ),
    upsert: jest.fn(),
  };
  const moduleRef = await Test.createTestingModule({
    imports: [
      AppModule.forRoot({
        logDestination: { write: (line: string) => logs.push(JSON.parse(line) as LogLine) },
      }),
    ],
    controllers: [FailClosedProbeController],
  })
    .overrideProvider(PG_POOL)
    .useValue({ query: jest.fn().mockResolvedValue({ rows: [] }), end: jest.fn() })
    .overrideProvider(REDIS_CLIENT)
    .useValue({ ping: jest.fn().mockResolvedValue('PONG'), isOpen: false, destroy: jest.fn() })
    .overrideProvider(USER_REPOSITORY)
    .useValue(users)
    .overrideProvider(ROBOT_REPOSITORY)
    .useValue(new InMemoryRobotRepository())
    .compile();

  // Nest declares its options as a class, but documents (and only reads) plain object literals.
  // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
  const app = moduleRef.createNestApplication<NestExpressApplication>({ bufferLogs: true });
  configureApp(app);
  await app.init();
  return { app, logs, users };
}

function login(t: TestApp, body: Record<string, unknown>) {
  return request(t.app.getHttpServer()).post('/api/v1/auth/login').send(body);
}

/** A token minted by the app's own token service: protected-route tests spend no login budget. */
async function tokenFor(t: TestApp, role: Role): Promise<string> {
  const tokens = t.app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
  return (await tokens.issue({ id: `user-${role}`, role })).accessToken;
}

/** A token for a given user id: GET /auth/me reads the user the token's `sub` names. */
async function tokenAs(t: TestApp, id: string, role: Role): Promise<string> {
  const tokens = t.app.get<AccessTokenService>(ACCESS_TOKEN_SERVICE);
  return (await tokens.issue({ id, role })).accessToken;
}

const OBSERVER_ID = '22222222-2222-4222-8222-222222222222';

beforeAll(async () => {
  const hasher = new Argon2PasswordHasher();
  seededUsers = [
    {
      id: '11111111-1111-4111-8111-111111111111',
      email: 'admin@robofleet.local',
      passwordHash: await hasher.hash(ADMIN_PASSWORD),
      role: 'ADMIN',
    },
    {
      id: OBSERVER_ID,
      email: 'observer@robofleet.local',
      passwordHash: await hasher.hash(OBSERVER_PASSWORD),
      role: 'OBSERVER',
    },
  ];
});

describe('POST /api/v1/auth/login', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  it('returns exactly { access_token, token_type, expires_in_s, role } for valid credentials', async () => {
    const res = await login(t, { email: 'admin@robofleet.local', password: ADMIN_PASSWORD })
      .expect(200)
      .expect('Content-Type', /^application\/json/)
      .expect('Cache-Control', 'no-store');

    const body = res.body as Record<string, unknown>;
    expect(Object.keys(body).sort()).toEqual([
      'access_token',
      'expires_in_s',
      'role',
      'token_type',
    ]);
    expect(body).toMatchObject({ token_type: 'Bearer', expires_in_s: 900, role: 'ADMIN' });
    expect(body.access_token).toMatch(/^[\w-]+\.[\w-]+\.[\w-]+$/);

    // The issued token opens a route that requires ADMIN.
    await request(t.app.getHttpServer())
      .post('/api/v1/robots')
      .set('Authorization', `Bearer ${String(body.access_token)}`)
      .send(robotBody('LOGIN-1'))
      .expect(201);

    // Neither the password nor the token reaches the logs.
    const text = JSON.stringify(t.logs);
    expect(text).not.toContain(ADMIN_PASSWORD);
    expect(text).not.toContain(String(body.access_token));
  });

  it('trims and lowercases the email before the lookup', async () => {
    await login(t, { email: '  Observer@RoboFleet.LOCAL ', password: OBSERVER_PASSWORD })
      .expect(200)
      .expect((res) => {
        expect(res.body).toMatchObject({ role: 'OBSERVER' });
      });
    expect(t.users.findByEmail).toHaveBeenLastCalledWith('observer@robofleet.local');
  });

  it('answers a wrong password and an unknown email with the same 401 problem details', async () => {
    const wrong = await login(t, { email: 'admin@robofleet.local', password: 'wrong-password' })
      .expect(401)
      .expect('Content-Type', PROBLEM_JSON);
    const unknown = await login(t, { email: 'nobody@robofleet.local', password: 'wrong-password' })
      .expect(401)
      .expect('Content-Type', PROBLEM_JSON);

    const strip = (body: unknown) => ({ ...(body as Record<string, unknown>), correlation_id: '' });
    expect(strip(wrong.body)).toEqual({
      type: 'about:blank',
      title: 'Unauthorized',
      status: 401,
      detail: 'Invalid email or password.',
      instance: '/api/v1/auth/login',
      correlation_id: '',
    });
    expect(strip(unknown.body)).toEqual(strip(wrong.body));
    expect(JSON.stringify(t.logs)).not.toContain('wrong-password');
  });
});

describe('POST /api/v1/auth/login input validation (400)', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  it.each([
    ['an invalid email', { email: 'not-an-email', password: ADMIN_PASSWORD }, 'email'],
    ['a missing password', { email: 'admin@robofleet.local' }, 'password'],
    ['a 7-character password', { email: 'admin@robofleet.local', password: '1234567' }, 'password'],
    [
      'a password over 256 characters (rejected before any hashing)',
      { email: 'admin@robofleet.local', password: 'x'.repeat(257) },
      'password',
    ],
    [
      'an unknown field',
      { email: 'admin@robofleet.local', password: ADMIN_PASSWORD, role: 'ADMIN' },
      'role',
    ],
  ])('rejects %s', async (_case, body, field) => {
    const res = await login(t, body).expect(400).expect('Content-Type', PROBLEM_JSON);

    const problem = res.body as { status: number; errors: { field: string; message: string }[] };
    expect(problem.status).toBe(400);
    expect(problem.errors.map((e) => e.field)).toContain(field);
    // Validation runs before the use case: no lookup, no argon2.
    expect(t.users.findByEmail).not.toHaveBeenCalled();
  });
});

describe('GET /api/v1/auth/me', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  const me = () => request(t.app.getHttpServer()).get('/api/v1/auth/me');

  it('answers an OBSERVER with exactly { sub, role }, never cached', async () => {
    const res = await me()
      .set('Authorization', `Bearer ${await tokenAs(t, OBSERVER_ID, 'OBSERVER')}`)
      .expect(200)
      .expect('Content-Type', /^application\/json/)
      .expect('Cache-Control', 'no-store');

    expect(res.body).toStrictEqual({ sub: OBSERVER_ID, role: 'OBSERVER' });
    expect(t.users.findById).toHaveBeenLastCalledWith(OBSERVER_ID);
  });

  it('reports the STORED role, not the one in the token (a demoted user)', async () => {
    // The token still says ADMIN; the store says OBSERVER.
    const res = await me()
      .set('Authorization', `Bearer ${await tokenAs(t, OBSERVER_ID, 'ADMIN')}`)
      .expect(200);

    expect(res.body).toStrictEqual({ sub: OBSERVER_ID, role: 'OBSERVER' });
  });

  it.each([
    ['a deleted user (valid token, unknown uuid)', '99999999-9999-4999-8999-999999999999'],
    ['a sub that is not a uuid', 'user-ADMIN'],
  ])('answers %s with the invalid-token 401 problem details', async (_case, sub) => {
    const res = await me()
      .set('Authorization', `Bearer ${await tokenAs(t, sub, 'ADMIN')}`)
      .expect(401)
      .expect('Content-Type', PROBLEM_JSON);

    expect(res.headers['www-authenticate']).toBe('Bearer');
    expect(res.body).toMatchObject({
      status: 401,
      detail: 'Missing or invalid access token.',
      instance: '/api/v1/auth/me',
    });
  });

  it('answers no token with 401, before any lookup', async () => {
    t.users.findById.mockClear();

    await me().expect(401).expect('Content-Type', PROBLEM_JSON);

    expect(t.users.findById).not.toHaveBeenCalled();
  });
});

describe('global guards', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  const robots = () => request(t.app.getHttpServer()).post('/api/v1/robots');
  let serial = 0;
  const newRobot = () => robotBody(`GUARD-${String((serial += 1))}`);

  it('an OBSERVER gets 403 problem details on POST /robots (ADR-0011 acceptance)', async () => {
    const res = await robots()
      .set('Authorization', `Bearer ${await tokenFor(t, 'OBSERVER')}`)
      .send(newRobot())
      .expect(403)
      .expect('Content-Type', PROBLEM_JSON);

    expect(res.body).toMatchObject({ status: 403, title: 'Forbidden', instance: '/api/v1/robots' });
  });

  it('an ADMIN gets 201 on POST /robots', async () => {
    await robots()
      .set('Authorization', `Bearer ${await tokenFor(t, 'ADMIN')}`)
      .send(newRobot())
      .expect(201);
  });

  it('no token gives 401 (not 403: authentication runs before the role check)', async () => {
    const res = await robots().send(newRobot()).expect(401).expect('Content-Type', PROBLEM_JSON);

    expect(res.headers['www-authenticate']).toBe('Bearer');
    expect(res.body).toMatchObject({ status: 401, detail: 'Missing or invalid access token.' });
  });

  it.each([
    ['a malformed token', 'Bearer not.a.jwt'],
    ['another scheme', 'Basic YWRtaW46YWRtaW4='],
  ])('%s gives 401', async (_case, header) => {
    await robots()
      .set('Authorization', header)
      .send(newRobot())
      .expect(401)
      .expect('Content-Type', PROBLEM_JSON);
  });

  it('fails closed: a route without @Roles gives 403, even to an ADMIN', async () => {
    const admin = `Bearer ${await tokenFor(t, 'ADMIN')}`;
    const res = await request(t.app.getHttpServer())
      .get('/api/v1/fail-closed-probe/undeclared')
      .set('Authorization', admin)
      .expect(403);

    expect(JSON.stringify(res.body)).not.toContain('leaked');
    await request(t.app.getHttpServer())
      .get('/api/v1/fail-closed-probe/declared')
      .set('Authorization', admin)
      .expect(200, { ok: true });
  });

  it('health stays public', async () => {
    await request(t.app.getHttpServer()).get('/health/live').expect(200);
    await request(t.app.getHttpServer()).get('/health/ready').expect(200);
  });
});

describe('login rate limit and other sites', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  it('spends no login attempt on refused requests', async () => {
    const attempt = { email: 'admin@robofleet.local', password: ADMIN_PASSWORD };
    for (let i = 0; i < 6; i += 1) {
      // What a page of another site can send without a CORS preflight.
      await request(t.app.getHttpServer())
        .post('/api/v1/auth/login')
        .set({ 'Sec-Fetch-Site': 'cross-site', 'Content-Type': 'text/plain' })
        .send(JSON.stringify(attempt))
        .expect(403);
      // The same page in a browser that sends no Sec-Fetch-Site.
      await login(t, attempt).set('Origin', 'http://evil.example').expect(403);
      await login(t, attempt).set('Host', 'evil.example').expect(403);
    }

    // The dashboard, through Vite.
    await login(t, attempt).set('Origin', 'http://127.0.0.1:5173').expect(200);
  });
});

describe('login rate limit', () => {
  let t: TestApp;

  beforeAll(async () => {
    t = await createApp();
  });

  afterAll(async () => {
    await t.app.close();
  });

  it('answers the 6th login within a minute with 429 problem details', async () => {
    const attempt = { email: 'admin@robofleet.local', password: 'wrong-password' };
    for (let i = 1; i <= 5; i += 1) {
      await login(t, attempt).expect(401);
    }

    const res = await login(t, attempt).expect(429).expect('Content-Type', PROBLEM_JSON);

    expect(res.body).toMatchObject({
      type: 'about:blank',
      title: 'Too Many Requests',
      status: 429,
      instance: '/api/v1/auth/login',
    });
    expect(Number(res.headers['retry-after'])).toBeGreaterThan(0);
    // The right password does not bypass the limit either.
    await login(t, { ...attempt, password: ADMIN_PASSWORD }).expect(429);
  });

  it('does not limit other routes', async () => {
    for (let i = 0; i < 8; i += 1) {
      await request(t.app.getHttpServer()).get('/health/live').expect(200);
    }
  });
});
