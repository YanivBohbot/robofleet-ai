import { Inject, Logger, Module, type OnApplicationShutdown } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { PrismaPg } from '@prisma/adapter-pg';

import type { AppConfig } from '../../config/app-config';
import { PrismaClient } from './generated/client';

/** Injection token of the shared Prisma Client. */
export const PRISMA_CLIENT = Symbol('PRISMA_CLIENT');

export type { PrismaClient } from './generated/client';

/**
 * Prisma 7 needs a driver adapter (ADR-0014 §3): the client talks to PostgreSQL through `pg`.
 * Building it never connects; the first query does, so the app boots even if PostgreSQL is down.
 * Also used by the seed script (src/seed.ts), outside Nest.
 */
export function createPrismaClient(connectionString: string): PrismaClient {
  const logger = new Logger('PrismaPool');
  const adapter = new PrismaPg(
    { connectionString },
    {
      // Without a listener, an idle connection that drops would crash the process.
      onPoolError: (error) => {
        logger.warn(`Idle PostgreSQL client error: ${error.message}`);
      },
    },
  );
  return new PrismaClient({ adapter });
}

/**
 * The Prisma Client, shared by the feature modules. Each module reads and writes only the tables of
 * its own PostgreSQL schema (`identity` for auth), through its own repository adapter.
 */
@Module({
  providers: [
    {
      provide: PRISMA_CLIENT,
      inject: [ConfigService],
      useFactory: (config: AppConfig): PrismaClient =>
        createPrismaClient(config.get('DATABASE_URL', { infer: true })),
    },
  ],
  exports: [PRISMA_CLIENT],
})
export class PrismaModule implements OnApplicationShutdown {
  constructor(@Inject(PRISMA_CLIENT) private readonly prisma: PrismaClient) {}

  async onApplicationShutdown(): Promise<void> {
    await this.prisma.$disconnect();
  }
}
