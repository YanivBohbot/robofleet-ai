import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import { UnknownUserError } from '../domain/errors';
import type { UserRepository } from './ports';

/**
 * "Who am I?" use case behind `GET /api/v1/auth/me`.
 *
 * Why it reads the store instead of echoing the token: a JWT carries the role it was issued with,
 * up to 15 minutes ago. A service that authorizes a sensitive action on the caller's role (the fleet
 * agent's maintenance approval, ADR-0020) must get the CURRENT role, from the auth module, which owns
 * the `identity` schema (ADR-0011). A deleted user gets UnknownUserError, never a stale role.
 *
 * It returns only the id and the role: the password hash and the email never leave the module here.
 */
export class CurrentUserService {
  constructor(private readonly users: Pick<UserRepository, 'findById'>) {}

  async current(userId: string): Promise<AuthenticatedUser> {
    const user = await this.users.findById(userId);
    if (user === null) {
      throw new UnknownUserError();
    }
    return { id: user.id, role: user.role };
  }
}
