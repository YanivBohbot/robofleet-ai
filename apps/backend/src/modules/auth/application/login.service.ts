import { randomBytes } from 'node:crypto';

import { InvalidCredentialsError } from '../domain/errors';
import { normalizeEmail } from '../domain/user';
import type {
  AccessTokenService,
  IssuedAccessToken,
  PasswordHasher,
  UserRepository,
} from './ports';

/**
 * Login use case: email + password → access token.
 *
 * Unknown email and wrong password end in the same InvalidCredentialsError. For an unknown email the
 * password is still verified, against a dummy hash made with the same parameters, so the response
 * time does not reveal which emails exist. The dummy hash is computed once, when the service is
 * built (application boot), so even the first such request costs the same as a real one.
 */
export class LoginService {
  private readonly dummyHash: Promise<string>;

  constructor(
    private readonly users: UserRepository,
    private readonly hasher: PasswordHasher,
    private readonly tokens: AccessTokenService,
  ) {
    this.dummyHash = hasher.hash(randomBytes(32).toString('base64url'));
    // Avoid an unhandled rejection at boot; a failure surfaces on the first unknown-email login.
    this.dummyHash.catch(() => undefined);
  }

  async login(email: string, password: string): Promise<IssuedAccessToken> {
    const user = await this.users.findByEmail(normalizeEmail(email));
    const hash = user?.passwordHash ?? (await this.dummyHash);
    const valid = await this.hasher.verify(hash, password);
    if (user === null || !valid) {
      throw new InvalidCredentialsError();
    }
    return this.tokens.issue({ id: user.id, role: user.role });
  }
}
