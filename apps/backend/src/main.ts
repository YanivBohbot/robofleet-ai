import { ConfigService } from '@nestjs/config';
import { NestFactory } from '@nestjs/core';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Logger } from 'nestjs-pino';

import { AppModule } from './app.module';
import { configureApp } from './bootstrap';
import type { AppConfig } from './config/app-config';
import { validateEnv } from './config/env.validation';

async function bootstrap(): Promise<void> {
  // Fail fast, before Nest starts: an invalid environment ends in one JSON line and exit code 1.
  // ConfigModule validates again with the same function and keeps the typed result.
  validateEnv(process.env);

  // Nest declares its options as a class, but documents (and only reads) plain object literals.
  // eslint-disable-next-line @typescript-eslint/no-unsafe-class-instance-assignment
  const app = await NestFactory.create<NestExpressApplication>(AppModule.forRoot(), {
    // Hold Nest's own startup lines until pino is installed, so every line is JSON.
    bufferLogs: true,
    // Throw instead of calling process.abort(), so the catch below logs one clean fatal line.
    abortOnError: false,
  });
  configureApp(app);
  // SIGTERM/SIGINT run onApplicationShutdown hooks (close the pg pool and the Redis client).
  app.enableShutdownHooks();

  const config = app.get<AppConfig>(ConfigService);
  const host = config.get('BACKEND_HOST', { infer: true });
  const port = config.get('BACKEND_PORT', { infer: true });
  await app.listen(port, host);
  app.get(Logger).log(`Listening on http://${host}:${String(port)}`, 'Bootstrap');
}

bootstrap().catch((error: unknown) => {
  // pino may not exist yet (e.g. invalid environment), so write the JSON line by hand.
  const line = {
    level: 'fatal',
    time: new Date().toISOString(),
    name: 'robofleet-backend',
    msg: 'Startup failed',
    error: error instanceof Error ? error.message : String(error),
  };
  process.stderr.write(`${JSON.stringify(line)}\n`);
  // exit() rather than exitCode: background sockets (Redis reconnects) would keep the process alive.
  process.exit(1);
});
