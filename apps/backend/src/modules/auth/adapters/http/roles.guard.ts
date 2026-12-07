import {
  ForbiddenException,
  Injectable,
  Logger,
  type CanActivate,
  type ExecutionContext,
} from '@nestjs/common';
import { Reflector } from '@nestjs/core';

import { declaredRoles, isPublicRoute } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';

const DENIED = 'Your role is not allowed to use this route.';

/**
 * Global guard #2 (APP_GUARD, registered after JwtAuthGuard, which sets `request.user`).
 * Fail closed (security-architecture.md §2): a non-public route must declare `@Roles(...)`; without
 * it the route is denied to everyone (403), so a forgotten decorator can never open a route.
 */
@Injectable()
export class RolesGuard implements CanActivate {
  private readonly logger = new Logger(RolesGuard.name);

  constructor(private readonly reflector: Reflector) {}

  canActivate(context: ExecutionContext): boolean {
    if (isPublicRoute(this.reflector, context)) {
      return true;
    }
    const allowed = declaredRoles(this.reflector, context);
    if (allowed === undefined) {
      // A programming error, not the caller's: say so in the logs, give the caller a plain 403.
      this.logger.warn(
        `Route ${context.getClass().name}.${context.getHandler().name} declares no @Roles: denied`,
      );
      throw new ForbiddenException(DENIED);
    }
    const user = context.switchToHttp().getRequest<AuthenticatedRequest>().user;
    if (user === undefined || !allowed.includes(user.role)) {
      throw new ForbiddenException(DENIED);
    }
    return true;
  }
}
