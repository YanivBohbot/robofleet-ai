import type { JwtModuleOptions, JwtService } from '@nestjs/jwt';

import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import { isRole } from '../../../common/auth/roles';
import type { AccessTokenService, IssuedAccessToken } from '../application/ports';
import { InvalidAccessTokenError } from '../domain/errors';

export const ACCESS_TOKEN_TTL_S = 900;
export const ACCESS_TOKEN_ISSUER = 'robofleet-backend';
export const ACCESS_TOKEN_AUDIENCE = 'robofleet-api';

/**
 * HS256 with a shared secret from the environment (ADR-0011, Phase 1). Verification pins the
 * algorithm, so a token signed with `none` or another algorithm is refused, and it requires our
 * issuer and audience. Phase 5 swaps this for RS256/JWKS from an OIDC provider.
 */
export function jwtModuleOptions(secret: string): JwtModuleOptions {
  return {
    secret,
    signOptions: {
      algorithm: 'HS256',
      expiresIn: ACCESS_TOKEN_TTL_S,
      issuer: ACCESS_TOKEN_ISSUER,
      audience: ACCESS_TOKEN_AUDIENCE,
    },
    verifyOptions: {
      algorithms: ['HS256'],
      issuer: ACCESS_TOKEN_ISSUER,
      audience: ACCESS_TOKEN_AUDIENCE,
    },
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

export class JwtAccessTokenService implements AccessTokenService {
  constructor(private readonly jwt: JwtService) {}

  async issue(user: AuthenticatedUser): Promise<IssuedAccessToken> {
    const accessToken = await this.jwt.signAsync({ role: user.role }, { subject: user.id });
    return { accessToken, expiresInS: ACCESS_TOKEN_TTL_S, role: user.role };
  }

  async verify(token: string): Promise<AuthenticatedUser> {
    let claims: unknown;
    try {
      claims = await this.jwt.verifyAsync<object>(token);
    } catch {
      // Expired, bad signature, wrong alg/iss/aud, malformed: the caller only learns "invalid".
      throw new InvalidAccessTokenError();
    }
    // A valid signature does not make the claims well-formed: check what we rely on.
    if (!isRecord(claims) || typeof claims.sub !== 'string' || claims.sub === '') {
      throw new InvalidAccessTokenError();
    }
    if (!isRole(claims.role)) {
      throw new InvalidAccessTokenError();
    }
    return { id: claims.sub, role: claims.role };
  }
}
