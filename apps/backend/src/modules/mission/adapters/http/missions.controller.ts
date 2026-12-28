import type { ServerResponse } from 'node:http';

import {
  Body,
  ConflictException,
  Controller,
  Get,
  HttpCode,
  HttpStatus,
  NotFoundException,
  Param,
  Post,
  Query,
  Req,
  Res,
  UnauthorizedException,
} from '@nestjs/common';

import { ALL_ROLES, Roles } from '../../../../common/auth/auth.decorators';
import type { AuthenticatedRequest } from '../../../../common/auth/authenticated-user';
import { API_PREFIX } from '../../../../common/http/api-prefix';
import { ExplainedHttpException } from '../../../../common/problem-details/explained-http.exception';
import { MissionService } from '../../application/mission.service';
import {
  MissionRefusedError,
  MissionUnavailableError,
  NotConfirmedError,
  NotFoundError,
} from '../../domain/errors';
import {
  CreateMissionDto,
  ListMissionsQueryDto,
  MissionIdParams,
  toMissionResponse,
  type MissionResponse,
} from './mission.dto';

/** Domain errors to HTTP. Their messages are written for the operator. */
function toHttpError(error: unknown): unknown {
  if (error instanceof NotFoundError) {
    return new NotFoundException(error.message);
  }
  if (error instanceof MissionRefusedError) {
    return new ConflictException(error.message);
  }
  if (error instanceof MissionUnavailableError) {
    return new ExplainedHttpException(HttpStatus.SERVICE_UNAVAILABLE, error.message);
  }
  if (error instanceof NotConfirmedError) {
    return new ExplainedHttpException(HttpStatus.GATEWAY_TIMEOUT, error.message);
  }
  return error;
}

async function orHttpError<T>(work: Promise<T>): Promise<T> {
  try {
    return await work;
  } catch (error) {
    throw toHttpError(error);
  }
}

/** JwtAuthGuard sets `user` on every non-public route; its absence is a wiring bug: fail closed. */
function callerId(request: AuthenticatedRequest): string {
  if (request.user === undefined) {
    throw new UnauthorizedException();
  }
  return request.user.id;
}

/** Missions (openapi tag `missions`, ADR-0026). */
@Controller('missions')
export class MissionsController {
  constructor(private readonly missions: MissionService) {}

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post()
  async create(
    @Body() body: CreateMissionDto,
    @Req() request: AuthenticatedRequest,
    @Res({ passthrough: true }) response: ServerResponse,
  ): Promise<MissionResponse> {
    const mission = await orHttpError(
      this.missions.create({
        robotId: body.robot_id,
        target: { xM: body.target.x_m, yM: body.target.y_m },
        requestedBy: callerId(request),
      }),
    );
    response.setHeader('Location', `/${API_PREFIX}/missions/${mission.missionId}`);
    return toMissionResponse(mission);
  }

  @Roles(...ALL_ROLES)
  @Get()
  async list(@Query() query: ListMissionsQueryDto): Promise<{ items: MissionResponse[] }> {
    const missions = await orHttpError(
      this.missions.list({ robotId: query.robot_id, limit: query.limit }),
    );
    return { items: missions.map(toMissionResponse) };
  }

  @Roles(...ALL_ROLES)
  @Get(':mission_id')
  async get(@Param() params: MissionIdParams): Promise<MissionResponse> {
    return toMissionResponse(await orHttpError(this.missions.get(params.mission_id)));
  }

  @Roles('ADMIN', 'FLEET_OPERATOR')
  @Post(':mission_id/cancel')
  @HttpCode(HttpStatus.OK)
  async cancel(
    @Param() params: MissionIdParams,
    @Req() request: AuthenticatedRequest,
  ): Promise<MissionResponse> {
    return toMissionResponse(
      await orHttpError(this.missions.cancel(params.mission_id, callerId(request))),
    );
  }
}
