import type { Role } from '../../../common/auth/roles';

/** A platform user (owned by the auth module, stored in the `identity` schema). */
export interface User {
  id: string;
  /** Normalized with `normalizeEmail`. */
  email: string;
  /** argon2id PHC string. Never leaves the auth module, never logged. */
  passwordHash: string;
  role: Role;
}

/** Emails are compared case-insensitively: trim and lowercase before every write and lookup. */
export function normalizeEmail(email: string): string {
  return email.trim().toLowerCase();
}
