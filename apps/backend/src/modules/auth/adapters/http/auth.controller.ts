import {
  Body,
  Controller,
  Header,
  HttpCode,
  HttpStatus,
  Post,
  UnauthorizedException,
  UseGuards,
} from '@nestjs/common';
import { ThrottlerGuard } from '@nestjs/throttler';

import { Public } from '../../../../common/auth/auth.decorators';
import { LoginService } from '../../application/login.service';
import { InvalidCredentialsError } from '../../domain/errors';
import { LoginDto, type LoginResponse } from './login.dto';

@Controller('auth')
export class AuthController {
  constructor(private readonly loginService: LoginService) {}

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
}
