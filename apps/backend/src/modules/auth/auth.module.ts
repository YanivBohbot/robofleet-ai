import { Module } from '@nestjs/common';
import { ConfigService } from '@nestjs/config';
import { APP_GUARD } from '@nestjs/core';
import { JwtModule, JwtService } from '@nestjs/jwt';
import { ThrottlerModule } from '@nestjs/throttler';

import type { AppConfig } from '../../config/app-config';
import {
  PRISMA_CLIENT,
  PrismaModule,
  type PrismaClient,
} from '../../infrastructure/prisma/prisma.module';
import { Argon2PasswordHasher } from './adapters/argon2-password-hasher';
import { AuthController } from './adapters/http/auth.controller';
import { JwtAuthGuard } from './adapters/http/jwt-auth.guard';
import { RolesGuard } from './adapters/http/roles.guard';
import { JwtAccessTokenService, jwtModuleOptions } from './adapters/jwt-access-token.service';
import { PrismaUserRepository } from './adapters/prisma-user.repository';
import { CurrentUserService } from './application/current-user.service';
import { LoginService } from './application/login.service';
import { TokenOwnerService } from './application/token-owner.service';
import {
  ACCESS_TOKEN_SERVICE,
  PASSWORD_HASHER,
  USER_REPOSITORY,
  type AccessTokenService,
  type PasswordHasher,
  type UserRepository,
} from './application/ports';

/**
 * Login rate limit: 5 attempts per 60 s per client IP. In-memory storage (Phase 1, one instance).
 * It applies only where `ThrottlerGuard` is bound (the login route). Unnamed on purpose: the
 * `default` throttler sends the standard `Retry-After` header; a named one sends `Retry-After-<name>`.
 */
export const LOGIN_THROTTLE = { limit: 5, ttl: 60_000 } as const;

/**
 * Authentication and authorization (ADR-0011, Phase 1): login, `GET /auth/me` (the caller's current
 * role, for other services), JWT access tokens and the two global guards. Owns the `identity` schema (single writer).
 */
@Module({
  imports: [
    PrismaModule,
    JwtModule.registerAsync({
      inject: [ConfigService],
      useFactory: (config: AppConfig) =>
        jwtModuleOptions(config.get('JWT_SECRET', { infer: true })),
    }),
    ThrottlerModule.forRoot([LOGIN_THROTTLE]),
  ],
  controllers: [AuthController],
  providers: [
    {
      provide: USER_REPOSITORY,
      inject: [PRISMA_CLIENT],
      useFactory: (prisma: PrismaClient) => new PrismaUserRepository(prisma),
    },
    { provide: PASSWORD_HASHER, useClass: Argon2PasswordHasher },
    {
      provide: ACCESS_TOKEN_SERVICE,
      inject: [JwtService],
      useFactory: (jwt: JwtService) => new JwtAccessTokenService(jwt),
    },
    {
      provide: LoginService,
      inject: [USER_REPOSITORY, PASSWORD_HASHER, ACCESS_TOKEN_SERVICE],
      useFactory: (users: UserRepository, hasher: PasswordHasher, tokens: AccessTokenService) =>
        new LoginService(users, hasher, tokens),
    },
    {
      provide: CurrentUserService,
      inject: [USER_REPOSITORY],
      useFactory: (users: UserRepository) => new CurrentUserService(users),
    },
    {
      provide: TokenOwnerService,
      inject: [ACCESS_TOKEN_SERVICE, USER_REPOSITORY],
      useFactory: (tokens: AccessTokenService, users: UserRepository) =>
        new TokenOwnerService(tokens, users),
    },
    // Global guards run in registration order: authenticate first, then check the role. Reversing
    // them would answer 403 instead of 401 to a caller without a token.
    { provide: APP_GUARD, useClass: JwtAuthGuard },
    { provide: APP_GUARD, useClass: RolesGuard },
  ],
  // The only thing other features may ask (through the composition root): whose token is this?
  exports: [TokenOwnerService],
})
export class AuthModule {}
