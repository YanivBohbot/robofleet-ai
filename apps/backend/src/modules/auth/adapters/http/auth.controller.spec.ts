import type { ServerResponse } from 'node:http';

import { UnauthorizedException } from '@nestjs/common';

import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import type { CurrentUserService } from '../../application/current-user.service';
import type { LoginService } from '../../application/login.service';
import { UnknownUserError } from '../../domain/errors';
import { AuthController } from './auth.controller';

const USER_ID = '44444444-4444-4444-8444-444444444444';

/** The controller's collaborators, as test doubles: `me` never touches the login service. */
const UNUSED_LOGIN: Partial<LoginService> = {};

function setup(current: jest.Mock) {
  const currentUser: Partial<CurrentUserService> = { current };
  const controller = new AuthController(
    UNUSED_LOGIN as LoginService,
    currentUser as CurrentUserService,
  );
  const response = { setHeader: jest.fn() };
  return { controller, response, asResponse: response as unknown as ServerResponse };
}

/** What JwtAuthGuard leaves on the request: the token's claims. */
function requestAs(role: 'ADMIN' | 'OBSERVER' | undefined): AuthenticatedRequest {
  const request: Partial<AuthenticatedRequest> =
    role === undefined ? {} : { user: { id: USER_ID, role } };
  return request as AuthenticatedRequest;
}

describe('AuthController.me', () => {
  it('answers exactly { sub, role } with the role of the store, not of the token', async () => {
    const current = jest.fn().mockResolvedValue({ id: USER_ID, role: 'OBSERVER' });
    const { controller, asResponse } = setup(current);

    // Token says ADMIN; the store says OBSERVER (demoted since the token was issued).
    const body = await controller.me(requestAs('ADMIN'), asResponse);

    expect(current).toHaveBeenCalledWith(USER_ID);
    expect(body).toStrictEqual({ sub: USER_ID, role: 'OBSERVER' });
  });

  it('maps UnknownUserError to a 401 with WWW-Authenticate: Bearer', async () => {
    const current = jest.fn().mockRejectedValue(new UnknownUserError());
    const { controller, response, asResponse } = setup(current);

    const error: unknown = await controller
      .me(requestAs('OBSERVER'), asResponse)
      .catch((e: unknown) => e);

    expect(error).toBeInstanceOf(UnauthorizedException);
    expect((error as UnauthorizedException).message).toBe('Missing or invalid access token.');
    expect(response.setHeader).toHaveBeenCalledWith('WWW-Authenticate', 'Bearer');
  });

  it('fails closed with 401 when no authenticated user is on the request', async () => {
    const current = jest.fn();
    const { controller, asResponse } = setup(current);

    await expect(controller.me(requestAs(undefined), asResponse)).rejects.toBeInstanceOf(
      UnauthorizedException,
    );
    expect(current).not.toHaveBeenCalled();
  });

  it('lets any other error through (a store outage stays a 5xx, not a 401)', async () => {
    const outage = new Error('connection refused');
    const current = jest.fn().mockRejectedValue(outage);
    const { controller, asResponse } = setup(current);

    await expect(controller.me(requestAs('OBSERVER'), asResponse)).rejects.toBe(outage);
  });
});
