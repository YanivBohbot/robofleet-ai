import type { Role } from '../../../../common/auth/roles';

/**
 * GET /api/v1/auth/me 200 body (openapi `getCurrentUser`). Exactly these two fields: the fleet agent
 * (`caller_role` in services/fleet-agent) parses `sub` and `role` and fails closed on anything else.
 * Built field by field in the controller, never by spreading a `User` (no email, no password hash).
 */
export interface MeResponse {
  /** The user id: the same value as the token's `sub` claim. */
  sub: string;
  /** The role stored now, which may differ from the token's `role` claim. */
  role: Role;
}
