import { IsOptional, IsString, Matches } from 'class-validator';

import type { LiveSnapshot } from '../../application/live-state.service';
import {
  ROBOT_ID_PATTERN,
  SITE_ID_PATTERN,
  type ConnectivityState,
  type OperationalStatus,
  type RobotLiveState,
} from '../../domain/live-state';

/** GET /api/v1/robots/live query (openapi `listLiveStates`). Unknown parameters are a 400. */
export class ListLiveStatesQueryDto {
  @IsOptional()
  @IsString()
  @Matches(SITE_ID_PATTERN)
  site_id?: string;
}

/** Path parameters of /api/v1/robots/{robot_id}/live (openapi `RobotId`). */
export class LiveRobotIdParams {
  @Matches(ROBOT_ID_PATTERN)
  robot_id!: string;
}

/** openapi `RobotLiveState`. Every property is always present; null means unknown. */
export interface RobotLiveStateResponse {
  robot_id: string;
  connectivity: ConnectivityState;
  operational_status: OperationalStatus | null;
  pose: { frame_id: 'map'; x_m: number; y_m: number; yaw_rad: number } | null;
  battery_percentage: number | null;
  charging: boolean | null;
  temperature_c: number | null;
  mission_id: string | null;
  mission_progress_percent: number | null;
  last_seen_at: string | null;
}

/** 200 body of GET /api/v1/robots/live. */
export interface LiveSnapshotResponse {
  items: RobotLiveStateResponse[];
  generated_at: string;
}

export function toRobotLiveStateResponse(state: RobotLiveState): RobotLiveStateResponse {
  const { pose } = state;
  return {
    robot_id: state.robotId,
    connectivity: state.connectivity,
    operational_status: state.operationalStatus,
    pose:
      pose === null
        ? null
        : { frame_id: pose.frameId, x_m: pose.xM, y_m: pose.yM, yaw_rad: pose.yawRad },
    battery_percentage: state.batteryPercentage,
    charging: state.charging,
    temperature_c: state.temperatureC,
    mission_id: state.missionId,
    mission_progress_percent: state.missionProgressPercent,
    last_seen_at: state.lastSeenAt,
  };
}

export function toLiveSnapshotResponse(snapshot: LiveSnapshot): LiveSnapshotResponse {
  return {
    items: snapshot.items.map(toRobotLiveStateResponse),
    generated_at: snapshot.generatedAt.toISOString(),
  };
}
