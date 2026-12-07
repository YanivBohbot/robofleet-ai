import type { ServerResponse } from 'node:http';

import {
  Inject,
  Injectable,
  UnauthorizedException,
  type CanActivate,
  type ExecutionContext,
} from '@nestjs/common';
import { Reflector } from '@nestjs/core';

import { isPublicRoute } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import { ACCESS_TOKEN_SERVICE, type AccessTokenService } from '../../application/ports';
import { InvalidAccessTokenError } from '../../domain/errors';

const BEARER = /^Bearer +(\S+)$/i;

/**
 * Global guard #1 (APP_GUARD, registered before RolesGuard). Every route needs a valid Bearer token
 * unless it is `@Public()`. On success the caller is attached as `request.user` for RolesGuard.
 * Any token problem gives the same 401, with `WWW-Authenticate: Bearer` (RFC 6750 §3).
 */
@Injectable()
export class JwtAuthGuard implements CanActivate {
  constructor(
    private readonly reflector: Reflector,
    @Inject(ACCESS_TOKEN_SERVICE) private readonly tokens: AccessTokenService,
  ) {}

  async canActivate(context: ExecutionContext): Promise<boolean> {
    if (isPublicRoute(this.reflector, context)) {
      return true;
    }
    // Only HTTP exists today. WebSocket handshake auth arrives in Phase 3: until then, fail closed.
    if (context.getType() !== 'http') {
      return false;
    }
    const http = context.switchToHttp();
    const request = http.getRequest<AuthenticatedRequest>();
    const token = BEARER.exec(request.headers.authorization ?? '')?.[1];
    if (token === undefined) {
      throw this.unauthorized(http.getResponse<ServerResponse>());
    }
    try {
      request.user = await this.tokens.verify(token);
    } catch (error) {
      if (error instanceof InvalidAccessTokenError) {
        throw this.unauthorized(http.getResponse<ServerResponse>());
      }
      throw error;
    }
    return true;
  }

  private unauthorized(response: ServerResponse): UnauthorizedException {
    response.setHeader('WWW-Authenticate', 'Bearer');
    return new UnauthorizedException(new InvalidAccessTokenError().message);
  }
}
