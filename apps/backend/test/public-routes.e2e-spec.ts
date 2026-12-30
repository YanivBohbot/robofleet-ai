// Who gets past the guards, on every route actually mounted by the real AppModule:
// - WITHOUT a token, only the three public routes below (CLAUDE.md: JWT on every endpoint except
//   health, plus login). A new route that is @Public() by mistake fails here;
// - with the simulator's token, those and POST /api/v1/robots, nothing else (ADR-0011);
// - with a foreign Host (DNS rebinding), none.
import { randomBytes } from 'node:crypto';

import { HttpAdapterHost } from '@nestjs/core';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Test } from '@nestjs/testing';
import request from 'supertest';

import { AppModule } from '../src/app.module';
import { configureApp } from '../src/bootstrap';
import { PG_POOL } from '../src/infrastructure/postgres/postgres.module';
import { REDIS_CLIENT } from '../src/infrastructure/redis/redis.module';
import {
  ACCESS_TOKEN_SERVICE,
  USER_REPOSITORY,
  type AccessTokenService,
} from '../src/modules/auth/application/ports';

const EXPECTED_PUBLIC = ['GET /health/live', 'GET /health/ready', 'POST /api/v1/auth/login'];

/** The parts of an Express 5 router layer this test reads. */
interface RouteLayer {
  route?: { path: string; methods: Record<string, boolean> };
}
interface ExpressApp {
  router: { stack: RouteLayer[] };
}

type Method = 'get' | 'post' | 'put' | 'patch' | 'delete';
const METHODS: readonly string[] = ['get', 'post', 'put', 'patch', 'delete'];

function isMethod(value: string): value is Method {
  return METHODS.includes(value);
}

describe('access to the routes of the real AppModule', () => {
  let app: NestExpressApplication;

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

  /**
   * Every controller route mounted on Express, with `:params` filled in. Nest mounts a handler as a
   * one-method route, and its middleware (pino-http, the global-prefix exclusions) as all-method
   * routes, which are skipped. Nest also mounts the excluded health routes twice: deduplicated.
   * Limit: an `@All()` handler would be skipped too; the codebase has none.
   */
  function mountedRoutes(): { method: Method; path: string }[] {
    const express = app.get(HttpAdapterHost).httpAdapter.getInstance<ExpressApp>();
    const seen = new Set<string>();
    return express.router.stack.flatMap((layer) => {
      const route = layer.route;
      const methods = Object.keys(route?.methods ?? {});
      const method = methods[0];
      if (
        route === undefined ||
        methods.length !== 1 ||
        method === undefined ||
        !isMethod(method)
      ) {
        return [];
      }
      const path = route.path.replace(/:\w+/g, 'probe');
      const key = `${method} ${path}`;
      if (seen.has(key)) {
        return [];
      }
      seen.add(key);
      return [{ method, path }];
    });
  }

  it('answers 401 without a token on every route except health and login', async () => {
    const routes = mountedRoutes();
    const publicRoutes: string[] = [];
    for (const { method, path } of routes) {
      const res = await request(app.getHttpServer())[method](path).send({});
      if (res.status !== 401) {
        publicRoutes.push(`${method.toUpperCase()} ${path}`);
      }
    }

    // Guard against a vacuous pass: the enumeration must have found the known routes.
    expect(routes.length).toBeGreaterThanOrEqual(EXPECTED_PUBLIC.length);
    expect(publicRoutes.sort()).toEqual([...EXPECTED_PUBLIC].sort());
  });

  it('refuses a foreign Host on every route, health and login included', async () => {
    const accepted: string[] = [];
    for (const { method, path } of mountedRoutes()) {
      const res = await request(app.getHttpServer())
        [method](path)
        .set('Host', 'evil.example')
        .send({});
      if (res.status !== 403) {
        accepted.push(`${method.toUpperCase()} ${path} ${String(res.status)}`);
      }
    }

    expect(accepted).toEqual([]);
  });

  it('answers 403 to the SIMULATOR role on every authenticated route but POST /robots', async () => {
    const { accessToken } = await app
      .get<AccessTokenService>(ACCESS_TOKEN_SERVICE)
      .issue({ id: '66666666-6666-4666-8666-666666666666', role: 'SIMULATOR' });
    const allowed: string[] = [];
    for (const { method, path } of mountedRoutes()) {
      const res = await request(app.getHttpServer())
        [method](path)
        .set('Authorization', `Bearer ${accessToken}`)
        .send({});
      if (res.status !== 403) {
        allowed.push(`${method.toUpperCase()} ${path} ${String(res.status)}`);
      }
    }

    expect(allowed.sort()).toEqual([
      'GET /health/live 200',
      'GET /health/ready 200',
      // 400: past the guards, stopped by the validation of the empty body.
      'POST /api/v1/auth/login 400',
      'POST /api/v1/robots 400',
    ]);
  });
});
