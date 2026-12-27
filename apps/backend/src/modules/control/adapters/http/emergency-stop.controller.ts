import {
  ConflictException,
  Controller,
  HttpCode,
  HttpStatus,
  NotFoundException,
  Param,
  Post,
  Req,
  UnauthorizedException,
} from '@nestjs/common';

import { Roles } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import { ExplainedHttpException } from '../../../../common/problem-details/explained-http.exception';
import { RobotCommandService } from '../../application/robot-command.service';
import { CommandNotSentError, UnknownRobotError } from '../../domain/errors';
import { EmergencyStopParams, type ConfirmedCommandResponse } from './emergency-stop.dto';

function toHttpError(error: unknown): unknown {
  if (error instanceof UnknownRobotError) {
    return new NotFoundException(error.message);
  }
  if (error instanceof CommandNotSentError) {
    return new ExplainedHttpException(HttpStatus.SERVICE_UNAVAILABLE, error.message);
  }
  return error;
}

/**
 * The emergency stop and its reset (ADR-0026). 200 means that the robot confirmed: every other
 * outcome is an error that says what is known. Simulation only, not certified functional safety.
 */
@Controller('robots/:robot_id/emergency-stop')
export class EmergencyStopController {
  constructor(private readonly commands: RobotCommandService) {}

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post()
  @HttpCode(HttpStatus.OK)
  stop(
    @Param() params: EmergencyStopParams,
    @Req() request: AuthenticatedRequest,
  ): Promise<ConfirmedCommandResponse> {
    return this.send('EMERGENCY_STOP', params.robot_id, request);
  }

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post('reset')
  @HttpCode(HttpStatus.OK)
  reset(
    @Param() params: EmergencyStopParams,
    @Req() request: AuthenticatedRequest,
  ): Promise<ConfirmedCommandResponse> {
    return this.send('RESET_EMERGENCY_STOP', params.robot_id, request);
  }

  private async send(
    type: 'EMERGENCY_STOP' | 'RESET_EMERGENCY_STOP',
    robotId: string,
    request: AuthenticatedRequest,
  ): Promise<ConfirmedCommandResponse> {
    // JwtAuthGuard sets `user` on every non-public route; its absence is a wiring bug: fail closed.
    if (request.user === undefined) {
      throw new UnauthorizedException();
    }
    let outcome;
    try {
      outcome = await this.commands.send(robotId, { type }, request.user.id);
    } catch (error) {
      throw toHttpError(error);
    }
    switch (outcome.result) {
      case 'ACCEPTED':
        return { command_id: outcome.commandId, robot_id: robotId, result: 'ACCEPTED' };
      case 'REJECTED':
        throw new ConflictException(
          `Robot ${robotId} rejected the command: ${outcome.reason ?? 'no reason given'}.`,
        );
      case 'SUPERSEDED':
        throw new ConflictException(
          'A newer emergency stop was requested: this command was not sent.',
        );
      case 'NOT_CONNECTED':
        throw new ExplainedHttpException(
          HttpStatus.SERVICE_UNAVAILABLE,
          `Robot ${robotId} is not connected: the command was not sent.`,
        );
      case 'NOT_CONFIRMED':
        throw new ExplainedHttpException(
          HttpStatus.GATEWAY_TIMEOUT,
          `Robot ${robotId} did not confirm in time. ${
            type === 'EMERGENCY_STOP'
              ? 'It may still be moving.'
              : 'Its emergency stop may or may not be reset.'
          }`,
        );
    }
  }
}
