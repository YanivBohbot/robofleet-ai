import { Inject, Injectable, Logger } from '@nestjs/common';
import { HealthIndicatorService } from '@nestjs/terminus';

import { REDIS_CLIENT, type RedisClient } from '../../infrastructure/redis/redis.module';
import { HEALTH_CHECK_TIMEOUT, hideFailure } from './health.constants';

@Injectable()
export class RedisHealthIndicator {
  private readonly logger = new Logger(RedisHealthIndicator.name);

  constructor(
    private readonly health: HealthIndicatorService,
    @Inject(REDIS_CLIENT) private readonly redis: RedisClient,
  ) {}

  /** Up when `PING` answers within the timeout. Fails at once while disconnected (no offline queue). */
  isHealthy(key: string) {
    return this.health
      .check(key)
      .attempt(() => this.redis.ping())
      .withSuccessData({})
      .withFailureData(hideFailure(this.logger, 'Redis'))
      .withTimeout(HEALTH_CHECK_TIMEOUT);
  }
}
