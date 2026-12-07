import { RequestMethod } from '@nestjs/common';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Logger } from 'nestjs-pino';

/** Prefix of every business endpoint (docs/contracts/openapi.yaml). Health stays at the root. */
export const API_PREFIX = 'api/v1';

/**
 * HTTP settings shared by `main.ts` and the e2e tests, so the tests exercise the real setup.
 * The app must have been created with `bufferLogs: true` for startup lines to reach pino.
 */
export function configureApp(app: NestExpressApplication): void {
  app.useLogger(app.get(Logger));
  // Do not advertise the framework in every response.
  app.disable('x-powered-by');
  app.setGlobalPrefix(API_PREFIX, {
    exclude: [
      { path: 'health/live', method: RequestMethod.GET },
      { path: 'health/ready', method: RequestMethod.GET },
    ],
  });
}
