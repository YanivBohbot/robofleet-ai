import { Type } from 'class-transformer';
import {
  IsInt,
  IsNumber,
  IsObject,
  IsOptional,
  Matches,
  Max,
  Min,
  ValidateNested,
} from 'class-validator';

import type { FailureReason, Mission, MissionState } from '../../domain/mission';

/** `RobotId` in openapi.yaml (same pattern as the fleet module's, which owns robot ids). */
const ROBOT_ID_PATTERN = /^rbt-[a-z0-9-]{1,40}$/;
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Metres in the map frame. `IsNumber` refuses NaN and infinity (`1e999` in JSON). */
export class MissionTargetDto {
  @IsNumber()
  x_m!: number;

  @IsNumber()
  y_m!: number;
}

/** POST /api/v1/missions body (openapi `CreateMissionRequest`). */
export class CreateMissionDto {
  @Matches(ROBOT_ID_PATTERN)
  robot_id!: string;

  // IsObject: ValidateNested alone accepts an empty array.
  @IsObject()
  @ValidateNested()
  @Type(() => MissionTargetDto)
  target!: MissionTargetDto;
}

/** GET /api/v1/missions query. */
export class ListMissionsQueryDto {
  @IsOptional()
  @Matches(ROBOT_ID_PATTERN)
  robot_id?: string;

  @IsOptional()
  @Type(() => Number)
  @IsInt()
  @Min(1)
  @Max(100)
  limit: number = 20;
}

export class MissionIdParams {
  @Matches(UUID_PATTERN)
  mission_id!: string;
}

/** openapi `Mission`. Every property is always present. */
export interface MissionResponse {
  mission_id: string;
  robot_id: string;
  target: { x_m: number; y_m: number };
  state: MissionState;
  failure_reason: FailureReason | null;
  created_at: string;
  started_at: string | null;
  ended_at: string | null;
}

export function toMissionResponse(mission: Mission): MissionResponse {
  return {
    mission_id: mission.missionId,
    robot_id: mission.robotId,
    target: { x_m: mission.target.xM, y_m: mission.target.yM },
    state: mission.state,
    failure_reason: mission.failureReason,
    created_at: mission.createdAt.toISOString(),
    started_at: mission.startedAt?.toISOString() ?? null,
    ended_at: mission.endedAt?.toISOString() ?? null,
  };
}
