import { Inject, Injectable, Logger } from '@nestjs/common';
import { HealthIndicatorService } from '@nestjs/terminus';
import type { Pool } from 'pg';

import { PG_POOL } from '../../infrastructure/postgres/postgres.module';
import { HEALTH_CHECK_TIMEOUT, hideFailure } from './health.constants';

@Injectable()
export class PostgresHealthIndicator {
  private readonly logger = new Logger(PostgresHealthIndicator.name);

  constructor(
    private readonly health: HealthIndicatorService,
    @Inject(PG_POOL) private readonly pool: Pool,
  ) {}

  /** Up when `SELECT 1` answers within the timeout. */
  isHealthy(key: string) {
    return this.health
      .check(key)
      .attempt(() => this.pool.query('SELECT 1'))
      .withSuccessData({})
      .withFailureData(hideFailure(this.logger, 'PostgreSQL'))
      .withTimeout(HEALTH_CHECK_TIMEOUT);
  }
}
