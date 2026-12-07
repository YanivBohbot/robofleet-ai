import { Controller, Get } from '@nestjs/common';
import { HealthCheck, HealthCheckService } from '@nestjs/terminus';

import { Public } from '../../common/auth/auth.decorators';
import { PostgresHealthIndicator } from './postgres.health';
import { RedisHealthIndicator } from './redis.health';

/**
 * Unauthenticated by design (CLAUDE.md security rules: health is the only exception to JWT, with
 * login). `@Public()` sits on each handler, not on the class, so a handler added here later is
 * protected by default. test/public-routes.e2e-spec.ts pins the full list of public routes.
 * - live: the process runs and serves HTTP. No dependency is checked, so a database outage never
 *   makes an orchestrator restart a healthy process.
 * - ready: the dependencies answer. 503 (as problem details) while one of them does not.
 */
@Controller('health')
export class HealthController {
  constructor(
    private readonly health: HealthCheckService,
    private readonly postgres: PostgresHealthIndicator,
    private readonly redis: RedisHealthIndicator,
  ) {}

  @Public()
  @Get('live')
  @HealthCheck()
  live() {
    return this.health.check([]);
  }

  @Public()
  @Get('ready')
  @HealthCheck()
  ready() {
    return this.health.check([
      () => this.postgres.isHealthy('postgres'),
      () => this.redis.isHealthy('redis'),
    ]);
  }
}
