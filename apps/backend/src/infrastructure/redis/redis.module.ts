import { Inject, Logger, Module, type OnApplicationShutdown } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { createClient } from 'redis';

import type { AppConfig } from '../../config/app-config';

/** Injection token of the shared Redis client. */
export const REDIS_CLIENT = Symbol('REDIS_CLIENT');

const RECONNECT_MAX_DELAY_MS = 2_000;

function describe(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

/**
 * Builds the client and starts connecting in the background. Reconnection is retried forever with
 * a capped exponential delay, so the app boots and reports "not ready" while Redis is down instead
 * of crashing. The offline queue is off: a command sent while disconnected fails at once instead of
 * piling up until Redis returns.
 */
function connectRedis(config: AppConfig) {
  const logger = new Logger('RedisClient');
  const client = createClient({
    url: config.get('REDIS_URL', { infer: true }),
    password: config.get('REDIS_PASSWORD', { infer: true }),
    disableOfflineQueue: true,
    socket: {
      connectTimeout: 2_000,
      reconnectStrategy: (retries: number) =>
        Math.min(100 * 2 ** Math.min(retries, 5), RECONNECT_MAX_DELAY_MS),
    },
  });
  // node-redis emits 'error' on every failed (re)connection. Without a listener Node treats it as
  // unhandled and the process exits.
  client.on('error', (error: unknown) => {
    logger.warn(`Redis client error: ${describe(error)}`);
  });
  client.connect().catch((error: unknown) => {
    logger.warn(`Redis connect failed: ${describe(error)}`);
  });
  return client;
}

/** Inferred from the factory: node-redis' generic defaults do not match `createClient`'s result. */
export type RedisClient = ReturnType<typeof connectRedis>;

/**
 * One Redis client for the backend. Today only the readiness check uses it; the live-state reader
 * (P1-11) will read `live:v1:*` with it, read-only (ADR-0007).
 */
@Module({
  providers: [{ provide: REDIS_CLIENT, inject: [ConfigService], useFactory: connectRedis }],
  exports: [REDIS_CLIENT],
})
export class RedisModule implements OnApplicationShutdown {
  constructor(@Inject(REDIS_CLIENT) private readonly client: RedisClient) {}

  onApplicationShutdown(): void {
    // destroy() rather than close(): close() waits for pending commands, which never finish while
    // Redis is unreachable. Nothing we send needs to complete at shutdown.
    if (this.client.isOpen) {
      this.client.destroy();
    }
  }
}
