import { RequestMethod } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import type { NestExpressApplication } from '@nestjs/platform-express';
import { Logger } from 'nestjs-pino';

import { API_PREFIX } from './common/http/api-prefix';
import type { AppConfig } from './config/app-config';
import { RobotChannelAdapter } from './modules/control/adapters/channel/robot-channel.adapter';
import { ROBOT_CHANNEL_ACCESS, type RobotChannelAccess } from './modules/control/application/ports';

/**
 * HTTP and WebSocket settings shared by `main.ts` and the e2e tests, so the tests exercise the real setup.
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
  app.useWebSocketAdapter(
    new RobotChannelAdapter(
      app,
      app.get<RobotChannelAccess>(ROBOT_CHANNEL_ACCESS),
      app.get<AppConfig>(ConfigService).get('BACKEND_ALLOWED_HOSTS', { infer: true }),
    ),
  );
}
