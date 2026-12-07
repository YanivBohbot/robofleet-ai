import { createHmac, randomBytes } from 'node:crypto';

import { JwtService } from '@nestjs/jwt';

import { InvalidAccessTokenError } from '../domain/errors';
import {
  ACCESS_TOKEN_AUDIENCE,
  ACCESS_TOKEN_ISSUER,
  ACCESS_TOKEN_TTL_S,
  JwtAccessTokenService,
  jwtModuleOptions,
} from './jwt-access-token.service';

const SECRET = randomBytes(32).toString('hex');
const USER = { id: '0b8f3c1e-8a63-4c55-9a43-5d6f0e1f2a3b', role: 'FLEET_OPERATOR' } as const;

function b64url(value: object): string {
  return Buffer.from(JSON.stringify(value)).toString('base64url');
}

/** A token signed by hand, to build what the library refuses to sign (e.g. `alg: none`). */
function handMade(header: object, payload: object, secret?: string): string {
  const body = `${b64url(header)}.${b64url(payload)}`;
  const signature =
    secret === undefined ? '' : createHmac('sha256', secret).update(body).digest('base64url');
  return `${body}.${signature}`;
}

function validClaims(overrides: Record<string, unknown> = {}): Record<string, unknown> {
  const now = Math.floor(Date.now() / 1000);
  return {
    sub: USER.id,
    role: USER.role,
    iss: ACCESS_TOKEN_ISSUER,
    aud: ACCESS_TOKEN_AUDIENCE,
    iat: now,
    exp: now + 60,
    ...overrides,
  };
}

describe('JwtAccessTokenService', () => {
  const service = new JwtAccessTokenService(new JwtService(jwtModuleOptions(SECRET)));

  it('issues an HS256 token for 15 minutes with sub, role, iss and aud', async () => {
    const issued = await service.issue(USER);

    expect(issued).toMatchObject({ expiresInS: 900, role: 'FLEET_OPERATOR' });
    expect(ACCESS_TOKEN_TTL_S).toBe(900);
    const [header, payload] = issued.accessToken.split('.');
    expect(JSON.parse(Buffer.from(header ?? '', 'base64url').toString())).toEqual({
      alg: 'HS256',
      typ: 'JWT',
    });
    const claims = JSON.parse(Buffer.from(payload ?? '', 'base64url').toString()) as Record<
      string,
      number | string
    >;
    expect(claims).toMatchObject({
      sub: USER.id,
      role: USER.role,
      iss: 'robofleet-backend',
      aud: 'robofleet-api',
    });
    expect(Number(claims.exp) - Number(claims.iat)).toBe(900);
  });

  it('verifies its own token and returns the user', async () => {
    const { accessToken } = await service.issue(USER);

    await expect(service.verify(accessToken)).resolves.toEqual(USER);
  });

  it('accepts a hand-made token with the right claims (control for the cases below)', async () => {
    const token = handMade({ alg: 'HS256', typ: 'JWT' }, validClaims(), SECRET);

    await expect(service.verify(token)).resolves.toEqual(USER);
  });

  it.each([
    ['alg none (unsigned)', handMade({ alg: 'none', typ: 'JWT' }, validClaims())],
    [
      'another HMAC algorithm (HS512)',
      new JwtService({ secret: SECRET }).sign(validClaims(), { algorithm: 'HS512' }),
    ],
    ['another secret', handMade({ alg: 'HS256' }, validClaims(), randomBytes(32).toString('hex'))],
    ['a wrong audience', handMade({ alg: 'HS256' }, validClaims({ aud: 'other-api' }), SECRET)],
    ['a wrong issuer', handMade({ alg: 'HS256' }, validClaims({ iss: 'someone-else' }), SECRET)],
    [
      'an expired token',
      handMade({ alg: 'HS256' }, validClaims({ iat: 1_000, exp: 1_900 }), SECRET),
    ],
    ['an unknown role', handMade({ alg: 'HS256' }, validClaims({ role: 'ROOT' }), SECRET)],
    ['no subject', handMade({ alg: 'HS256' }, validClaims({ sub: undefined }), SECRET)],
    ['garbage', 'not-a-jwt'],
  ])('rejects %s', async (_case, token) => {
    await expect(service.verify(token)).rejects.toBeInstanceOf(InvalidAccessTokenError);
  });
});
