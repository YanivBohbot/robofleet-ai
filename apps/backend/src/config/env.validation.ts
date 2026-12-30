// class-transformer reads `design:type` metadata through the Reflect API polyfill. Nest loads it
// too, but this file must work on its own (unit tests, and main.ts validates before Nest starts).
import 'reflect-metadata';

import { Transform, plainToInstance } from 'class-transformer';
import {
  IsEmail,
  IsIn,
  IsInt,
  IsNotEmpty,
  IsString,
  IsUrl,
  Matches,
  Max,
  Min,
  MinLength,
  validateSync,
  type ValidationError,
} from 'class-validator';

export const NODE_ENVS = ['development', 'test', 'production'] as const;
export type NodeEnv = (typeof NODE_ENVS)[number];

/**
 * JWT_SECRET values published in this repository (.env.example, docs). Anyone can sign tokens with
 * them, so startup refuses them unless NODE_ENV is explicitly `development`.
 */
export const KNOWN_EXAMPLE_JWT_SECRETS: readonly string[] = [
  'dev-only-jwt-secret-do-not-use-elsewhere-0123456789abcdef',
];

const HOST_NAME = /^[a-z0-9_-]+(\.[a-z0-9_-]+)*\.?$/i;

export const LOG_LEVELS = ['fatal', 'error', 'warn', 'info', 'debug', 'trace', 'silent'] as const;
export type LogLevel = (typeof LOG_LEVELS)[number];

/**
 * Every environment variable the backend reads, validated once at startup (fail fast).
 * `.env.example` documents each one. Defaults are local-development values only.
 */
export class EnvironmentVariables {
  // Explicit type annotations are required: class-transformer reads the emitted `design:type`
  // metadata to convert strings, and an inferred `= 3000` emits `Object` instead of `Number`.

  @IsIn(NODE_ENVS)
  NODE_ENV: NodeEnv = 'development';

  /** Bind address. 127.0.0.1 by default: the backend is not exposed on the LAN. */
  @IsString()
  @IsNotEmpty()
  BACKEND_HOST: string = '127.0.0.1';

  @IsInt()
  @Min(1)
  @Max(65_535)
  BACKEND_PORT: number = 3000;

  /**
   * Comma-separated names, besides localhost and any IP address, that a request may carry in its
   * Host header (src/common/http/request-source.ts). Kubernetes needs the Service's name here.
   */
  @Transform(({ value }: { value: unknown }) =>
    String(value)
      .split(',')
      .map((name) => name.trim())
      .filter((name) => name !== ''),
  )
  @Matches(HOST_NAME, {
    each: true,
    message: '$property must be a comma-separated list of host names, without scheme or port',
  })
  BACKEND_ALLOWED_HOSTS: string[] = [];

  @IsIn(LOG_LEVELS)
  LOG_LEVEL: LogLevel = 'info';

  /** postgresql://user:password@127.0.0.1:5432/db. Contains a secret: never log it. */
  @IsUrl({ protocols: ['postgres', 'postgresql'], require_protocol: true, require_tld: false })
  DATABASE_URL!: string;

  /** redis://127.0.0.1:6379, without credentials (the password is REDIS_PASSWORD). */
  @IsUrl({ protocols: ['redis', 'rediss'], require_protocol: true, require_tld: false })
  REDIS_URL!: string;

  @IsString()
  @IsNotEmpty()
  REDIS_PASSWORD!: string;

  /** HS256 signing key of the access tokens (ADR-0011). At least 32 characters. Never log it. */
  @IsString()
  @MinLength(32)
  JWT_SECRET!: string;

  /** The only account that may open the robot command channel (ADR-0026). */
  @IsEmail()
  ROBOT_CHANNEL_EMAIL: string = 'simulator@robofleet.local';
}

/** Thrown when the environment is invalid. The message names variables and rules, never values. */
export class InvalidEnvironmentError extends Error {
  constructor(readonly problems: readonly string[]) {
    super(`Invalid environment configuration:\n  - ${problems.join('\n  - ')}`);
    this.name = 'InvalidEnvironmentError';
  }
}

function describe(error: ValidationError): string {
  // `constraints` holds rule messages such as "BACKEND_PORT must be an integer number".
  // `error.value` is deliberately ignored: it could be a password or a URL with credentials.
  const rules = Object.values(error.constraints ?? {}).join('; ');
  return rules === '' ? `${error.property} is invalid` : rules;
}

/** `ConfigModule.forRoot({ validate })` hook: converts strings to the declared types, then validates. */
export function validateEnv(raw: Record<string, unknown>): EnvironmentVariables {
  const env = plainToInstance(EnvironmentVariables, raw, { enableImplicitConversion: true });
  const errors = validateSync(env, {
    skipMissingProperties: false,
    validationError: { target: false, value: false },
  });
  if (errors.length > 0) {
    throw new InvalidEnvironmentError(errors.map(describe));
  }
  // Checked on the raw input, not on `env.NODE_ENV`: the `development` default must not unlock a
  // published secret on a deployment that forgot to set NODE_ENV (fail closed).
  if (raw.NODE_ENV !== 'development' && KNOWN_EXAMPLE_JWT_SECRETS.includes(env.JWT_SECRET)) {
    throw new InvalidEnvironmentError([
      'JWT_SECRET is a published example value: set a unique random secret outside development',
    ]);
  }
  return env;
}
