import type { IncomingMessage, ServerResponse } from 'node:http';

import {
  Controller,
  ForbiddenException,
  Get,
  UnauthorizedException,
  type ExecutionContext,
} from '@nestjs/common';
import { Reflector } from '@nestjs/core';

import { ALL_ROLES, Public, Roles } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import type { Role } from '../../../../common/auth/roles';
import type { AccessTokenService } from '../../application/ports';
import { InvalidAccessTokenError } from '../../domain/errors';
import { JwtAuthGuard } from './jwt-auth.guard';
import { RolesGuard } from './roles.guard';

@Controller('demo')
class DemoController {
  @Roles('ADMIN')
  @Get('admin')
  admin(): void {}

  @Roles(...ALL_ROLES)
  @Get('any')
  any(): void {}

  @Roles()
  @Get('nobody')
  nobody(): void {}

  @Get('undeclared')
  undeclared(): void {}

  @Public()
  @Get('open')
  open(): void {}
}

@Public()
@Controller('open-class')
class PublicController {
  @Get()
  index(): void {}
}

type Handler = keyof DemoController | 'index';

function contextFor(handler: Handler, request: Partial<AuthenticatedRequest>) {
  const controller = handler === 'index' ? PublicController : DemoController;
  const prototype = controller.prototype as unknown as Record<string, () => void>;
  const response = { setHeader: jest.fn() };
  const context = {
    getType: () => 'http',
    getHandler: () => prototype[handler],
    getClass: () => controller,
    switchToHttp: () => ({
      getRequest: () => request as IncomingMessage,
      getResponse: () => response as unknown as ServerResponse,
    }),
  } as unknown as ExecutionContext;
  return { context, response };
}

describe('RolesGuard', () => {
  const guard = new RolesGuard(new Reflector());
  const as = (role: Role) => ({ user: { id: 'u1', role } });

  it('allows a role listed in @Roles', () => {
    expect(guard.canActivate(contextFor('admin', as('ADMIN')).context)).toBe(true);
  });

  it('denies a role that is not listed (403)', () => {
    expect(() => guard.canActivate(contextFor('admin', as('OBSERVER')).context)).toThrow(
      ForbiddenException,
    );
  });

  it('allows every human role on @Roles(...ALL_ROLES), and not the simulator', () => {
    for (const role of ALL_ROLES) {
      expect(guard.canActivate(contextFor('any', as(role)).context)).toBe(true);
    }
    expect(() => guard.canActivate(contextFor('any', as('SIMULATOR')).context)).toThrow(
      ForbiddenException,
    );
  });

  it('fails closed: a route without @Roles metadata is denied (403), even to ADMIN', () => {
    expect(() => guard.canActivate(contextFor('undeclared', as('ADMIN')).context)).toThrow(
      ForbiddenException,
    );
  });

  it('denies everyone on an empty @Roles()', () => {
    expect(() => guard.canActivate(contextFor('nobody', as('ADMIN')).context)).toThrow(
      ForbiddenException,
    );
  });

  it('denies when no user is attached to the request', () => {
    expect(() => guard.canActivate(contextFor('any', {}).context)).toThrow(ForbiddenException);
  });

  it('skips @Public routes, on the handler or on the class', () => {
    expect(guard.canActivate(contextFor('open', {}).context)).toBe(true);
    expect(guard.canActivate(contextFor('index', {}).context)).toBe(true);
  });
});

describe('JwtAuthGuard', () => {
  const user = { id: 'u1', role: 'ADMIN' as const };
  const tokens: AccessTokenService = {
    issue: jest.fn(),
    verify: jest.fn((token: string) =>
      token === 'good-token'
        ? Promise.resolve(user)
        : Promise.reject(new InvalidAccessTokenError()),
    ),
  };
  const guard = new JwtAuthGuard(new Reflector(), tokens);

  it('attaches the verified user for a valid Bearer token', async () => {
    const request: Partial<AuthenticatedRequest> = {
      headers: { authorization: 'Bearer good-token' },
    };

    await expect(guard.canActivate(contextFor('admin', request).context)).resolves.toBe(true);
    expect(request.user).toEqual(user);
  });

  it.each([
    ['no Authorization header', {}],
    ['another scheme', { authorization: 'Basic YWRtaW46cGFzcw==' }],
    ['an empty Bearer token', { authorization: 'Bearer ' }],
    ['an invalid token', { authorization: 'Bearer forged-token' }],
  ])('answers 401 with WWW-Authenticate for %s', async (_case, headers) => {
    const { context, response } = contextFor('admin', { headers });

    await expect(guard.canActivate(context)).rejects.toBeInstanceOf(UnauthorizedException);
    expect(response.setHeader).toHaveBeenCalledWith('WWW-Authenticate', 'Bearer');
  });

  it('lets @Public routes through without a token', async () => {
    await expect(guard.canActivate(contextFor('open', { headers: {} }).context)).resolves.toBe(
      true,
    );
    await expect(guard.canActivate(contextFor('index', { headers: {} }).context)).resolves.toBe(
      true,
    );
  });

  it('does not turn an unexpected verifier failure into a 401', async () => {
    const broken = new JwtAuthGuard(new Reflector(), {
      issue: jest.fn(),
      verify: () => Promise.reject(new Error('boom')),
    });
    const { context } = contextFor('admin', { headers: { authorization: 'Bearer x' } });

    await expect(broken.canActivate(context)).rejects.toThrow('boom');
  });
});
