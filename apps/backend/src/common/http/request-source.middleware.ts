import type { IncomingMessage, ServerResponse } from 'node:http';

import { ForbiddenException, Inject, Injectable, type NestMiddleware } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';

import type { AppConfig } from '../../config/app-config';
import { checkRequestSource } from './request-source';

/**
 * Refuses HTTP requests that come from another site, before any guard (so before the login
 * throttle). AppModule mounts it: it runs after the pino middleware and its exception goes through
 * ProblemDetailsFilter. WebSocket upgrades skip middleware: RobotChannelAdapter checks them.
 */
@Injectable()
export class RequestSourceMiddleware implements NestMiddleware<IncomingMessage, ServerResponse> {
  constructor(@Inject(ConfigService) private readonly config: AppConfig) {}

  use(request: IncomingMessage, _response: ServerResponse, next: () => void): void {
    const allowedNames = this.config.get('BACKEND_ALLOWED_HOSTS', { infer: true });
    const source = checkRequestSource(request.headers, allowedNames);
    if (source === 'FOREIGN_HOST') {
      throw new ForbiddenException('This Host is not allowed.');
    }
    if (source === 'CROSS_SITE') {
      throw new ForbiddenException('Cross-site requests are not allowed.');
    }
    next();
  }
}
