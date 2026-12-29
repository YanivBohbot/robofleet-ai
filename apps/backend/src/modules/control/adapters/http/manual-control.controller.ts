import { Body, Controller, HttpCode, HttpStatus, Param, Post, Req } from '@nestjs/common';

import { Roles } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import { ManualDrivingService } from '../../application/manual-driving.service';
import { callerOf, toHttpError } from './http-errors';
import {
  DriveOrderDto,
  DrivingSessionParams,
  ManualControlParams,
  toDrivingStateResponse,
  type DrivingSessionResponse,
  type DrivingStateResponse,
} from './manual-control.dto';

/**
 * Drive a robot by hand (ADR-0027): take control, send motion orders, release. The service limits
 * the orders of each session, so these routes do not use the ThrottlerGuard of the login.
 * Simulation only, not certified functional safety.
 */
@Controller('robots/:robot_id/manual-control')
export class ManualControlController {
  constructor(private readonly driving: ManualDrivingService) {}

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post()
  async take(
    @Param() params: ManualControlParams,
    @Req() request: AuthenticatedRequest,
  ): Promise<DrivingSessionResponse> {
    try {
      const sessionId = await this.driving.take(params.robot_id, callerOf(request));
      return { session_id: sessionId, robot_id: params.robot_id };
    } catch (error) {
      throw toHttpError(error);
    }
  }

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post(':session_id/drive')
  @HttpCode(HttpStatus.OK)
  drive(
    @Param() params: DrivingSessionParams,
    @Body() body: DriveOrderDto,
    @Req() request: AuthenticatedRequest,
  ): DrivingStateResponse {
    const { robot_id, session_id } = params;
    const order = {
      sequence: body.sequence,
      linearMps: body.linear_mps,
      angularRadps: body.angular_radps,
    };
    try {
      return toDrivingStateResponse(
        this.driving.drive(robot_id, session_id, callerOf(request).id, order),
      );
    } catch (error) {
      throw toHttpError(error);
    }
  }

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post(':session_id/release')
  @HttpCode(HttpStatus.OK)
  async release(
    @Param() params: DrivingSessionParams,
    @Req() request: AuthenticatedRequest,
  ): Promise<DrivingSessionResponse> {
    const { robot_id, session_id } = params;
    try {
      await this.driving.release(robot_id, session_id, callerOf(request).id);
      return { session_id, robot_id };
    } catch (error) {
      throw toHttpError(error);
    }
  }
}
