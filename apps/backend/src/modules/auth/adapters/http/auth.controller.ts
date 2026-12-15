import type { ServerResponse } from 'node:http';

import {
  Body,
  Controller,
  Get,
  Header,
  HttpCode,
  HttpStatus,
  Post,
  Req,
  Res,
  UnauthorizedException,
  UseGuards,
} from '@nestjs/common';
import { ThrottlerGuard } from '@nestjs/throttler';

import { ALL_ROLES, Public, Roles } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import { CurrentUserService } from '../../application/current-user.service';
import { LoginService } from '../../application/login.service';
import { InvalidCredentialsError, UnknownUserError } from '../../domain/errors';
import { LoginDto, type LoginResponse } from './login.dto';
import type { MeResponse } from './me.dto';

@Controller('auth')
export class AuthController {
  constructor(
    private readonly loginService: LoginService,
    private readonly currentUser: CurrentUserService,
  ) {}

  /**
   * Public, but rate-limited per client IP (5 requests per 60 s, LOGIN_THROTTLE in
   * AuthModule). The throttler runs after the global auth guards (which let @Public through) and
   * before validation, so malformed attempts count too. The 6th request gets 429 problem details.
   */
  @Public()
  @UseGuards(ThrottlerGuard)
  @Post('login')
  @HttpCode(HttpStatus.OK)
  // RFC 6749 §5.1: a response that carries a token must not be cached.
  @Header('Cache-Control', 'no-store')
  async login(@Body() body: LoginDto): Promise<LoginResponse> {
    try {
      const issued = await this.loginService.login(body.email, body.password);
      return {
        access_token: issued.accessToken,
        token_type: 'Bearer',
        expires_in_s: issued.expiresInS,
        role: issued.role,
      };
    } catch (error) {
      if (error instanceof InvalidCredentialsError) {
        throw new UnauthorizedException(error.message);
      }
      throw error;
    }
  }

  /**
   * The caller's id and CURRENT role, read from the user store (CurrentUserService), not echoed
   * from the token. Other services that authorize on the role ask here (the fleet agent's
   * maintenance approval, ADR-0020) because they cannot verify our tokens themselves.
   *
   * Any authenticated role, OBSERVER included. Not rate-limited, like every authenticated route:
   * the throttle protects password guessing, and a caller here already holds a valid token. A token
   * whose user was deleted gets the same 401 as an invalid token. Body: exactly `{ sub, role }`.
   */
  @Roles(...ALL_ROLES)
  @Get('me')
  // Per-user answer: no shared cache may keep it, and a role change must show at once.
  @Header('Cache-Control', 'no-store')
  async me(
    @Req() request: AuthenticatedRequest,
    @Res({ passthrough: true }) response: ServerResponse,
  ): Promise<MeResponse> {
    // JwtAuthGuard sets `user` on every non-public route; its absence is a wiring bug: fail closed.
    const caller = request.user;
    if (caller === undefined) {
      throw this.unauthorized(response, new UnknownUserError().message);
    }
    try {
      const user = await this.currentUser.current(caller.id);
      return { sub: user.id, role: user.role };
    } catch (error) {
      if (error instanceof UnknownUserError) {
        throw this.unauthorized(response, error.message);
      }
      throw error;
    }
  }

  /** RFC 6750 §3: a 401 on a Bearer-protected resource carries `WWW-Authenticate`, as in JwtAuthGuard. */
  private unauthorized(response: ServerResponse, message: string): UnauthorizedException {
    response.setHeader('WWW-Authenticate', 'Bearer');
    return new UnauthorizedException(message);
  }
}
