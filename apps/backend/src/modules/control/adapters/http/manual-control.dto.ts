import { IsInt, IsNumber, Matches, Max, Min } from 'class-validator';

import { MAX_ANGULAR_RADPS, MAX_LINEAR_MPS } from '../../domain/robot-command';
import {
  ROBOT_ID_PATTERN,
  UUID_PATTERN,
  type DrivingReport,
  type DrivingState,
} from '../../domain/robot-message';

/** Path parameters of /api/v1/robots/{robot_id}/manual-control (openapi `RobotId`). */
export class ManualControlParams {
  @Matches(ROBOT_ID_PATTERN)
  robot_id!: string;
}

export class DrivingSessionParams extends ManualControlParams {
  @Matches(UUID_PATTERN)
  session_id!: string;
}

/**
 * Body of one motion order (openapi `DriveOrder`). Strict on purpose: the simulator closes the
 * channel of ALL its robots, emergency stop included, when it receives an invalid order.
 */
export class DriveOrderDto {
  // Max: IsInt alone accepts 1e300.
  @IsInt()
  @Min(1)
  @Max(Number.MAX_SAFE_INTEGER)
  sequence!: number;

  // IsNumber refuses NaN and infinity (`1e999` in JSON).
  @IsNumber()
  @Min(-MAX_LINEAR_MPS)
  @Max(MAX_LINEAR_MPS)
  linear_mps!: number;

  @IsNumber()
  @Min(-MAX_ANGULAR_RADPS)
  @Max(MAX_ANGULAR_RADPS)
  angular_radps!: number;
}

/** openapi `DrivingSession`. */
export interface DrivingSessionResponse {
  session_id: string;
  robot_id: string;
}

/** openapi `DrivingState`. Every property is null until the robot has sent its first state. */
export interface DrivingStateResponse {
  state: DrivingState | null;
  last_sequence: number | null;
  pose: { frame_id: 'map'; x_m: number; y_m: number; yaw_rad: number } | null;
  velocity: { linear_x_mps: number; angular_z_radps: number } | null;
}

export function toDrivingStateResponse(report: DrivingReport | null): DrivingStateResponse {
  if (report === null) {
    return { state: null, last_sequence: null, pose: null, velocity: null };
  }
  const { state, lastSequence, pose, velocity } = report;
  return {
    state,
    last_sequence: lastSequence,
    pose: { frame_id: 'map', x_m: pose.xM, y_m: pose.yM, yaw_rad: pose.yawRad },
    velocity: { linear_x_mps: velocity.linearMps, angular_z_radps: velocity.angularRadps },
  };
}
