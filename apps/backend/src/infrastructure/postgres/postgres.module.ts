import { Inject, Logger, Module, type OnApplicationShutdown } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { Pool } from 'pg';

import type { AppConfig } from '../../config/app-config';

/** Injection token of the shared `pg.Pool`. */
export const PG_POOL = Symbol('PG_POOL');

/**
 * A small PostgreSQL pool, used by the readiness check. Fleet persistence (P1-07) goes through
 * Prisma; this pool stays for health pings so `/health/ready` does not depend on Prisma internals.
 * Creating it never connects: the first query does, so the app boots even if PostgreSQL is down.
 */
@Module({
  providers: [
    {
      provide: PG_POOL,
      inject: [ConfigService],
      useFactory: (config: AppConfig): Pool => {
        const pool = new Pool({
          connectionString: config.get('DATABASE_URL', { infer: true }),
          max: 2,
          connectionTimeoutMillis: 2_000,
          idleTimeoutMillis: 10_000,
        });
        // An idle client that loses its connection emits 'error' on the pool. Without a listener
        // Node treats it as unhandled and the process exits.
        pool.on('error', (error) => {
          new Logger('PostgresPool').warn(`Idle PostgreSQL client error: ${error.message}`);
        });
        return pool;
      },
    },
  ],
  exports: [PG_POOL],
})
export class PostgresModule implements OnApplicationShutdown {
  constructor(@Inject(PG_POOL) private readonly pool: Pool) {}

  async onApplicationShutdown(): Promise<void> {
    await this.pool.end();
  }
}
