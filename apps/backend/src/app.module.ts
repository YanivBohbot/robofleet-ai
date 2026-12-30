import {
  Module,
  ValidationPipe,
  type DynamicModule,
  type MiddlewareConsumer,
  type NestModule,
} from '@nestjs/common';
import { ConfigModule, ConfigService } from '@nestjs/config';
import { APP_FILTER, APP_PIPE } from '@nestjs/core';
import { LoggerModule } from 'nestjs-pino';
import type { DestinationStream } from 'pino';

import { RequestSourceMiddleware } from './common/http/request-source.middleware';
import { buildLoggerParams } from './common/logging/logger-params';
import { ProblemDetailsFilter } from './common/problem-details/problem-details.filter';
import { validationExceptionFactory } from './common/validation/validation-errors';
import type { AppConfig } from './config/app-config';
import { validateEnv } from './config/env.validation';
import { AuthModule } from './modules/auth/auth.module';
import { FleetModule } from './modules/fleet/fleet.module';
import { HealthModule } from './modules/health/health.module';
import { MissionModule } from './modules/mission/mission.module';
import {
  RobotReportsToMissions,
  controlModule,
  liveStateModule,
  missionWiring,
} from './wiring/robot-missions';

export interface AppModuleOptions {
  /** Log sink. stdout when omitted; tests pass an in-memory stream to assert on log lines. */
  logDestination?: DestinationStream;
}

/**
 * Root module: wires configuration, logging, the error format, input validation and the feature
 * modules. AuthModule installs the global guards: every route needs a token and a declared role
 * unless it is @Public() (see src/common/auth/auth.decorators.ts).
 */
@Module({})
export class AppModule implements NestModule {
  configure(consumer: MiddlewareConsumer): void {
    consumer.apply(RequestSourceMiddleware).forRoutes('{*path}');
  }

  static forRoot(options: AppModuleOptions = {}): DynamicModule {
    return {
      module: AppModule,
      imports: [
        ConfigModule.forRoot({
          isGlobal: true,
          cache: true,
          // The process environment is the only source. `pnpm start` loads the root .env with
          // Node's --env-file-if-exists; containers get real environment variables.
          ignoreEnvFile: true,
          validate: validateEnv,
        }),
        LoggerModule.forRootAsync({
          inject: [ConfigService],
          useFactory: (config: AppConfig) =>
            buildLoggerParams(config.get('LOG_LEVEL', { infer: true }), options.logDestination),
        }),
        AuthModule,
        // Before FleetModule: Nest mounts routes in module order, and the fleet route
        // GET /robots/:robot_id would otherwise answer GET /robots/live (robot_id "live" -> 400).
        liveStateModule,
        controlModule,
        MissionModule.forRoot(missionWiring),
        FleetModule,
        HealthModule,
      ],
      providers: [
        { provide: APP_FILTER, useClass: ProblemDetailsFilter },
        RobotReportsToMissions,
        {
          // Every request body and query is validated against its DTO. Unknown fields are an error
          // (400), not silently dropped: a typo in a field name must not pass unnoticed. Failures are
          // reported as `errors: [{ field, message }]` (openapi Problem.errors). No implicit type
          // conversion: a numeric query parameter needs `@Type(() => Number)` on its DTO property.
          provide: APP_PIPE,
          useValue: new ValidationPipe({
            whitelist: true,
            forbidNonWhitelisted: true,
            transform: true,
            exceptionFactory: validationExceptionFactory,
          }),
        },
      ],
    };
  }
}
