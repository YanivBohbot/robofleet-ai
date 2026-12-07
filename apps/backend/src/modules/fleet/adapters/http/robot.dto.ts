import { Type } from 'class-transformer';
import {
  ArrayMaxSize,
  IsArray,
  IsIn,
  IsInt,
  IsOptional,
  IsString,
  Matches,
  Max,
  Min,
  ValidateBy,
  ValidateIf,
} from 'class-validator';

import {
  CAPABILITIES,
  MODEL_PATTERN,
  ROBOT_ID_PATTERN,
  SERIAL_NUMBER_PATTERN,
  SITE_ID_PATTERN,
  VERSION_PATTERN,
  type Capability,
  type Robot,
  type RobotRegistration,
} from '../../domain/robot';

/** Present (even `null`): validate it. Absent: skip. Unlike @IsOptional, `null` is not accepted. */
const unlessAbsent = ValidateIf((_object: unknown, value: unknown) => value !== undefined);

/**
 * openapi `uniqueItems`, in linear time. class-validator's @ArrayUnique filters with indexOf
 * (quadratic), and class-validator runs every constraint of a property even when @ArrayMaxSize has
 * already failed, so a 100 KB array of capabilities would cost seconds of CPU per request.
 */
function UniqueItems(): PropertyDecorator {
  return ValidateBy({
    name: 'uniqueItems',
    validator: {
      validate: (value: unknown) => Array.isArray(value) && new Set(value).size === value.length,
      defaultMessage: () => '$property must not contain duplicate values',
    },
  });
}

/**
 * POST /api/v1/robots body (openapi `RegisterRobotRequest`, additionalProperties: false). Robot
 * payloads are untrusted: every field is bounded, unknown fields are rejected by the global pipe.
 */
export class RegisterRobotDto {
  @IsString()
  @Matches(SERIAL_NUMBER_PATTERN)
  serial_number!: string;

  @IsString()
  @Matches(MODEL_PATTERN)
  model!: string;

  @IsString()
  @Matches(SITE_ID_PATTERN)
  site_id!: string;

  @IsArray()
  @ArrayMaxSize(CAPABILITIES.length)
  @UniqueItems()
  @IsIn(CAPABILITIES, { each: true })
  capabilities!: Capability[];

  @unlessAbsent
  @IsString()
  @Matches(VERSION_PATTERN)
  firmware_version?: string;

  @unlessAbsent
  @IsString()
  @Matches(VERSION_PATTERN)
  software_version?: string;
}

/**
 * GET /api/v1/robots query (openapi `listRobots`). Query values are strings and the global pipe
 * has no implicit conversion, hence `@Type(() => Number)` on `limit`.
 */
export class ListRobotsQueryDto {
  @IsOptional()
  @IsString()
  @Matches(SITE_ID_PATTERN)
  site_id?: string;

  @IsOptional()
  @IsString()
  @Matches(MODEL_PATTERN)
  model?: string;

  @Type(() => Number)
  @IsInt()
  @Min(1)
  @Max(200)
  limit: number = 50;

  /** Opaque; decoded by the controller (robot-cursor.ts). */
  @IsOptional()
  @IsString()
  cursor?: string;
}

/** Path parameters of /api/v1/robots/{robot_id} (openapi `RobotId`). */
export class RobotIdParams {
  @Matches(ROBOT_ID_PATTERN)
  robot_id!: string;
}

/** openapi `Robot`. Field names follow the API's snake_case; absent versions are `null`. */
export interface RobotResponse {
  robot_id: string;
  serial_number: string;
  model: string;
  site_id: string;
  capabilities: Capability[];
  firmware_version: string | null;
  software_version: string | null;
  lifecycle_state: Robot['lifecycleState'];
  registered_at: string;
}

export interface RobotPageResponse {
  items: RobotResponse[];
  next_cursor: string | null;
}

export function toRegistration(body: RegisterRobotDto): RobotRegistration {
  return {
    serialNumber: body.serial_number,
    model: body.model,
    siteId: body.site_id,
    capabilities: body.capabilities,
    firmwareVersion: body.firmware_version ?? null,
    softwareVersion: body.software_version ?? null,
  };
}

export function toRobotResponse(robot: Robot): RobotResponse {
  return {
    robot_id: robot.robotId,
    serial_number: robot.serialNumber,
    model: robot.model,
    site_id: robot.siteId,
    capabilities: [...robot.capabilities],
    firmware_version: robot.firmwareVersion,
    software_version: robot.softwareVersion,
    lifecycle_state: robot.lifecycleState,
    registered_at: robot.registeredAt.toISOString(),
  };
}
