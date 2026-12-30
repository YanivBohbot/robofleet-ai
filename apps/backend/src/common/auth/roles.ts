/**
 * Platform roles (security-architecture.md §2, `Role` in docs/contracts/openapi.yaml). Shared kernel:
 * every feature module declares the roles of its routes with them. Plain TypeScript, no framework.
 */
export const HUMAN_ROLES = [
  'ADMIN',
  'FLEET_OPERATOR',
  'ROBOTICS_ENGINEER',
  'MAINTENANCE_ENGINEER',
  'OBSERVER',
] as const;

/** Every role a token may carry: the human ones, and the simulator's service account. */
export const ROLES = [...HUMAN_ROLES, 'SIMULATOR'] as const;

export type Role = (typeof ROLES)[number];

export function isRole(value: unknown): value is Role {
  return typeof value === 'string' && (ROLES as readonly string[]).includes(value);
}
