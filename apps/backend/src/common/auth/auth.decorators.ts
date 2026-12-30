import { SetMetadata, type ExecutionContext } from '@nestjs/common';
import type { Reflector } from '@nestjs/core';

import { HUMAN_ROLES, type Role } from './roles';

/**
 * Route access metadata, read by the global guards of the auth module (JwtAuthGuard, then
 * RolesGuard). It lives in the shared kernel because every feature module declares it, and a module
 * may not import the auth module (ADR-0002 boundaries).
 *
 * Rules (security-architecture.md §2):
 * - Every route needs a valid Bearer token, unless it is `@Public()`.
 * - An authenticated route must declare `@Roles(...)`. A route without it is denied (403): access is
 *   never granted by omission (fail closed). `@Roles(...ALL_ROLES)` means "any human role".
 */

export const IS_PUBLIC_KEY = 'robofleet:isPublic';
export const ROLES_KEY = 'robofleet:roles';

/** The five human roles. SIMULATOR is not one: a route must name it to let the simulator in. */
export const ALL_ROLES: readonly Role[] = HUMAN_ROLES;

/** No token and no role check. Health probes and login only. */
export const Public = () => SetMetadata(IS_PUBLIC_KEY, true);

/** Roles allowed on a handler or a controller. The handler's list replaces the controller's. */
export const Roles = (...roles: Role[]) => SetMetadata(ROLES_KEY, roles);

/** True when the handler or its controller is `@Public()`. */
export function isPublicRoute(reflector: Reflector, context: ExecutionContext): boolean {
  return (
    reflector.getAllAndOverride<boolean | undefined>(IS_PUBLIC_KEY, [
      context.getHandler(),
      context.getClass(),
    ]) === true
  );
}

/** The `@Roles` list of the handler, else of its controller; `undefined` when neither declares one. */
export function declaredRoles(
  reflector: Reflector,
  context: ExecutionContext,
): readonly Role[] | undefined {
  return reflector.getAllAndOverride<readonly Role[] | undefined>(ROLES_KEY, [
    context.getHandler(),
    context.getClass(),
  ]);
}
