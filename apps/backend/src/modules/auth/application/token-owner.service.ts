import { UnknownUserError } from '../domain/errors';
import { normalizeEmail } from '../domain/user';
import type { AccessTokenService, UserRepository } from './ports';

/**
 * "Does this token belong to that account?" The robot command channel asks it for the simulator's
 * service account (ADR-0026). The answer is a boolean, so the password hash never leaves this module.
 */
export class TokenOwnerService {
  constructor(
    private readonly tokens: Pick<AccessTokenService, 'verify'>,
    private readonly users: Pick<UserRepository, 'findById'>,
  ) {}

  /** Rejects with InvalidAccessTokenError, or UnknownUserError when the user was deleted. */
  async ownsToken(email: string, token: string): Promise<boolean> {
    const { id } = await this.tokens.verify(token);
    const user = await this.users.findById(id);
    if (user === null) {
      throw new UnknownUserError();
    }
    return user.email === normalizeEmail(email);
  }
}
