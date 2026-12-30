// In-process HTTP tests of the real AppModule and HTTP setup (configureApp). PostgreSQL and Redis
// are replaced by fakes, so this suite needs no Docker; test/*.int-spec.ts covers the real ones.
import { randomBytes } from 'node:crypto';
import { once } from 'node:events';
import { connect, type AddressInfo } from 'node:net';

import { BadRequestException, Body, Controller, Get, Post } from '@nestjs/common';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import { IsString } from 'class-validator';
import request from 'supertest';

import { AppModule } from '../src/app.module';
import { configureApp } from '../src/bootstrap';
import { Public } from '../src/common/auth/auth.decorators';
import { PG_POOL } from '../src/infrastructure/postgres/postgres.module';
import { REDIS_CLIENT } from '../src/infrastructure/redis/redis.module';

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;
const PROBLEM_JSON = /^application\/problem\+json/;

class ProbeDto {
  @IsString()
  name!: string;
}

/** Routes that exist only in this test, to trigger each kind of error. Auth is covered elsewhere. */
@Public()
@Controller('probe')
class ProbeController {
  @Get('crash')
  crash(): never {
    throw new Error('connection to db-7.internal refused for user admin');
  }

  @Get('invalid')
  invalid(): never {
    throw new BadRequestException(['serial must be a string', 'model should not be empty']);
  }

  @Get('ok')
  ok(): { ok: true } {
    return { ok: true };
  }

  @Post('validated')
  validated(@Body() body: ProbeDto): { ok: string } {
    return { ok: body.name };
  }
}

type LogLine = Record<string, unknown>;

describe('backend HTTP (e2e, fake dependencies)', () => {
  let app: NestExpressApplication;
  const logs: LogLine[] = [];
  const pool = { query: jest.fn(), end: jest.fn() };
  const redis = { ping: jest.fn(), isOpen: false, destroy: jest.fn() };

  beforeAll(async () => {
    process.env.DATABASE_URL = 'postgresql://user:pw@127.0.0.1:5432/test';
    process.env.REDIS_URL = 'redis://127.0.0.1:6379';
    process.env.REDIS_PASSWORD = 'test-only';
    process.env.LOG_LEVEL = 'info';
    process.env.JWT_SECRET = randomBytes(32).toString('hex');
    process.env.BACKEND_ALLOWED_HOSTS = 'backend.robofleet.svc.cluster.local';

    const moduleRef = await Test.createTestingModule({
      imports: [
        AppModule.forRoot({
          logDestination: { write: (line: string) => logs.push(JSON.parse(line) as LogLine) },
        }),
      ],
      controllers: [ProbeController],
    })
      .overrideProvider(PG_POOL)
      .useValue(pool)
      .overrideProvider(REDIS_CLIENT)
      .useValue(redis)
      .compile();

    // Nest declares its options as a class, but documents (and only reads) plain object literals.
    // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
    app = moduleRef.createNestApplication<NestExpressApplication>({ bufferLogs: true });
    configureApp(app);
    await app.init();
  });

  afterAll(async () => {
    await app.close();
  });

  beforeEach(() => {
    logs.length = 0;
    pool.query.mockResolvedValue({ rows: [{ '?column?': 1 }] });
    redis.ping.mockResolvedValue('PONG');
  });

  describe('health', () => {
    it('GET /health/live answers 200 without touching any dependency', async () => {
      pool.query.mockRejectedValue(new Error('down'));
      redis.ping.mockRejectedValue(new Error('down'));

      const res = await request(app.getHttpServer()).get('/health/live').expect(200);

      expect(res.body).toMatchObject({ status: 'ok' });
      expect(pool.query).not.toHaveBeenCalled();
      expect(redis.ping).not.toHaveBeenCalled();
    });

    it('GET /health/ready answers 200 when PostgreSQL and Redis answer', async () => {
      const res = await request(app.getHttpServer()).get('/health/ready').expect(200);

      expect(res.body).toMatchObject({
        status: 'ok',
        details: { postgres: { status: 'up' }, redis: { status: 'up' } },
      });
    });

    it('GET /health/ready answers 503 problem details when Redis is down, hiding the driver error', async () => {
      redis.ping.mockRejectedValue(new Error('WRONGPASS invalid username-password pair'));

      const res = await request(app.getHttpServer())
        .get('/health/ready')
        .set('x-correlation-id', 'ready-check-1')
        .expect(503)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        type: 'about:blank',
        title: 'Service Unavailable',
        status: 503,
        instance: '/health/ready',
        correlation_id: 'ready-check-1',
        checks: {
          postgres: { status: 'up' },
          redis: { status: 'down', message: 'unreachable' },
        },
      });
      expect(JSON.stringify(res.body)).not.toContain('WRONGPASS');
      // ...but the real cause is logged server-side, with the caller's correlation id.
      const warning = logs.find((l) => String(l.msg).includes('Redis readiness check failed'));
      expect(warning).toMatchObject({ level: 40, correlation_id: 'ready-check-1' });
      expect(String(warning?.msg)).toContain('WRONGPASS');
    });

    it('GET /health/ready times out a hanging dependency after 1 s', async () => {
      pool.query.mockReturnValue(new Promise(() => undefined));

      const started = Date.now();
      const res = await request(app.getHttpServer()).get('/health/ready').expect(503);

      expect(Date.now() - started).toBeLessThan(3_000);
      expect(res.body).toMatchObject({ checks: { postgres: { status: 'down' } } });
    });
  });

  describe('correlation id', () => {
    it('echoes a valid caller id and puts it on the request log line', async () => {
      await request(app.getHttpServer())
        .get('/api/v1/probe/ok')
        .set('x-correlation-id', 'caller-id-42')
        .expect(200)
        .expect('x-correlation-id', 'caller-id-42');

      const completed = logs.find((l) => l.msg === 'request completed');
      expect(completed).toMatchObject({ correlation_id: 'caller-id-42' });
    });

    it('replaces an invalid caller id with a generated UUID', async () => {
      const res = await request(app.getHttpServer())
        .get('/api/v1/probe/ok')
        .set('x-correlation-id', 'bad id with spaces')
        .expect(200);

      expect(res.headers['x-correlation-id']).toMatch(UUID);
    });

    it('generates an id when the caller sends none', async () => {
      const res = await request(app.getHttpServer()).get('/api/v1/probe/ok').expect(200);
      expect(res.headers['x-correlation-id']).toMatch(UUID);
    });

    it('does not log health probes (they would drown the useful lines)', async () => {
      await request(app.getHttpServer()).get('/health/live').expect(200);
      expect(logs.find((l) => l.msg === 'request completed')).toBeUndefined();
    });
  });

  describe('problem details (RFC 9457)', () => {
    it('answers an unknown route with 404 problem details', async () => {
      const res = await request(app.getHttpServer())
        .get('/api/v1/does-not-exist?token=abc')
        .expect(404)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        type: 'about:blank',
        title: 'Not Found',
        status: 404,
        // The query string is dropped: it could carry a secret.
        instance: '/api/v1/does-not-exist',
      });
      const body = res.body as Record<string, unknown>;
      expect(body.correlation_id).toBe(res.headers['x-correlation-id']);
    });

    it('lists plain 400 messages in `errors` as { message } items (openapi Problem.errors)', async () => {
      const res = await request(app.getHttpServer())
        .get('/api/v1/probe/invalid')
        .expect(400)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({
        status: 400,
        title: 'Bad Request',
        detail: 'The request is invalid.',
        errors: [{ message: 'serial must be a string' }, { message: 'model should not be empty' }],
      });
    });

    it('lists DTO validation failures in `errors` as { field, message } items', async () => {
      const res = await request(app.getHttpServer())
        .post('/api/v1/probe/validated')
        .send({ name: 42, extra: true })
        .expect(400)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toMatchObject({ status: 400, detail: 'The request is invalid.' });
      const errors = (res.body as { errors: unknown[] }).errors;
      expect(errors).toEqual(
        expect.arrayContaining([
          { field: 'name', message: 'name must be a string' },
          { field: 'extra', message: 'This field is not allowed.' },
        ]),
      );
      expect(errors).toHaveLength(2);
    });

    it('hides internals on a 500 and logs the error with the same correlation id', async () => {
      const res = await request(app.getHttpServer())
        .get('/api/v1/probe/crash')
        .set('x-correlation-id', 'crash-1')
        .expect(500)
        .expect('Content-Type', PROBLEM_JSON);

      expect(res.body).toEqual({
        type: 'about:blank',
        title: 'Internal Server Error',
        status: 500,
        instance: '/api/v1/probe/crash',
        correlation_id: 'crash-1',
      });
      expect(JSON.stringify(res.body)).not.toMatch(/db-7|admin|stack/);

      const errorLine = logs.find((l) => l.msg === 'Unhandled error while processing the request');
      expect(errorLine).toMatchObject({ level: 50, correlation_id: 'crash-1' });
      expect(JSON.stringify(errorLine)).toContain('db-7.internal');
    });

    it('does not advertise the framework', async () => {
      const res = await request(app.getHttpServer()).get('/api/v1/probe/ok').expect(200);
      expect(res.headers['x-powered-by']).toBeUndefined();
    });
  });

  describe('requests from another site (Host and Sec-Fetch-Site)', () => {
    const requestLines = () => logs.filter((l) => l.msg === 'request completed');

    it.each([
      ['a foreign Host', { Host: 'evil.example' }, 'This Host is not allowed.'],
      [
        'a cross-site page',
        { 'Sec-Fetch-Site': 'cross-site' },
        'Cross-site requests are not allowed.',
      ],
    ])('refuses %s with 403 problem details, logged once', async (_case, headers, detail) => {
      const res = await request(app.getHttpServer())
        .get('/api/v1/probe/ok')
        .set({ ...headers, 'x-correlation-id': 'foreign-1' })
        .expect(403)
        .expect('Content-Type', PROBLEM_JSON)
        .expect('x-correlation-id', 'foreign-1');

      expect(res.body).toEqual({
        type: 'about:blank',
        title: 'Forbidden',
        status: 403,
        detail,
        instance: '/api/v1/probe/ok',
        correlation_id: 'foreign-1',
      });
      expect(logs).toHaveLength(1);
      expect(requestLines()).toMatchObject([
        { correlation_id: 'foreign-1', res: { statusCode: 403 } },
      ]);
    });

    it('refuses a foreign Host on a health probe too, and logs it', async () => {
      await request(app.getHttpServer())
        .get('/health/live')
        .set('Host', 'evil.example')
        .expect(403)
        .expect('Content-Type', PROBLEM_JSON);

      expect(requestLines()).toMatchObject([{ res: { statusCode: 403 } }]);
    });

    it('refuses a request without a Host (HTTP/1.0)', async () => {
      const server = app.getHttpServer().listen(0, '127.0.0.1');
      await once(server, 'listening');
      const socket = connect((server.address() as AddressInfo).port, '127.0.0.1');
      let answer = '';
      socket.on('data', (chunk) => (answer += chunk.toString()));
      socket.write('GET /health/live HTTP/1.0\r\n\r\n');
      await once(socket, 'close');
      server.close();
      await once(server, 'close');

      expect(answer).toMatch(/^HTTP\/1\.1 403 Forbidden/);
    });

    it('accepts a name of BACKEND_ALLOWED_HOSTS, and a same-origin page', async () => {
      await request(app.getHttpServer())
        .get('/api/v1/probe/ok')
        .set('Host', 'backend.robofleet.svc.cluster.local.:3000')
        .expect(200);
      await request(app.getHttpServer())
        .get('/api/v1/probe/ok')
        .set('Sec-Fetch-Site', 'same-origin')
        .expect(200);
    });
  });

  it('redacts credentials from request logs', async () => {
    await request(app.getHttpServer())
      .get('/api/v1/probe/ok')
      .set('Authorization', 'Bearer super-secret-token')
      .set('Cookie', 'session=abc')
      .expect(200);

    const text = JSON.stringify(logs);
    expect(text).not.toContain('super-secret-token');
    expect(text).not.toContain('session=abc');
    expect(text).toContain('[REDACTED]');
  });
});
