import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import type { Role } from '../../../common/auth/roles';
import type { User } from '../domain/user';

/**
 * Ports of the auth module. The application layer depends on these interfaces only; adapters
 * (Prisma, argon2, JWT) implement them and the module wires them with the tokens below.
 */

/** Users in the `identity` schema. The auth module is its only writer. */
export interface UserRepository {
  /** `email` must already be normalized. */
  findByEmail(email: string): Promise<User | null>;
  /** `null` when no user has this id, including when the id is not a UUID (never an error). */
  findById(id: string): Promise<User | null>;
  /** Creates the user, or updates the hash and role of the existing one (keyed by email). */
  upsert(input: { email: string; passwordHash: string; role: Role }): Promise<User>;
}

export interface PasswordHasher {
  hash(password: string): Promise<string>;
  verify(hash: string, password: string): Promise<boolean>;
}

export interface IssuedAccessToken {
  accessToken: string;
  expiresInS: number;
  role: Role;
}

export interface AccessTokenService {
  issue(user: AuthenticatedUser): Promise<IssuedAccessToken>;
  /** Rejects with InvalidAccessTokenError for any token that is not ours, valid and current. */
  verify(token: string): Promise<AuthenticatedUser>;
}

export const USER_REPOSITORY = Symbol('USER_REPOSITORY');
export const PASSWORD_HASHER = Symbol('PASSWORD_HASHER');
export const ACCESS_TOKEN_SERVICE = Symbol('ACCESS_TOKEN_SERVICE');
