import { Module, type DynamicModule } from '@nestjs/common';
import { ConfigModule, ConfigService } from '@nestjs/config';
import { APP_FILTER } from '@nestjs/core';
import { LoggerModule } from 'nestjs-pino';
import type { DestinationStream } from 'pino';

import { buildLoggerParams } from './common/logging/logger-params';
import { ProblemDetailsFilter } from './common/problem-details/problem-details.filter';
import type { AppConfig } from './config/app-config';
import { validateEnv } from './config/env.validation';
import { HealthModule } from './modules/health/health.module';

export interface AppModuleOptions {
  /** Log sink. stdout when omitted; tests pass an in-memory stream to assert on log lines. */
  logDestination?: DestinationStream;
}

/** Root module: wires configuration, logging, the error format and the feature modules. */
@Module({})
export class AppModule {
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
        HealthModule,
      ],
      providers: [{ provide: APP_FILTER, useClass: ProblemDetailsFilter }],
    };
  }
}
