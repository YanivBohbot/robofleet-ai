import { Matches } from 'class-validator';

import { ROBOT_ID_PATTERN } from '../../domain/robot-message';

/** Path parameters of /api/v1/robots/{robot_id}/emergency-stop (openapi `RobotId`). */
export class EmergencyStopParams {
  @Matches(ROBOT_ID_PATTERN)
  robot_id!: string;
}

/** 200 body (openapi `ConfirmedCommand`): only sent when the robot confirmed. */
export interface ConfirmedCommandResponse {
  command_id: string;
  robot_id: string;
  result: 'ACCEPTED';
}
