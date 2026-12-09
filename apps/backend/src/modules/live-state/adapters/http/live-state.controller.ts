import {
  Controller,
  Get,
  NotFoundException,
  Param,
  Query,
  ServiceUnavailableException,
} from '@nestjs/common';

import { ALL_ROLES, Roles } from '../../../../common/auth/auth.decorators';
import { LiveStateService } from '../../application/live-state.service';
import { LiveStateUnavailableError, RobotNotRegisteredError } from '../../domain/errors';
import {
  ListLiveStatesQueryDto,
  LiveRobotIdParams,
  toLiveSnapshotResponse,
  toRobotLiveStateResponse,
  type LiveSnapshotResponse,
  type RobotLiveStateResponse,
} from './live-state.dto';

/**
 * Domain errors -> HTTP (problem details through the global filter). The 503 carries no detail:
 * the filter never exposes a 5xx cause, and the reader has logged it server-side.
 * LiveSnapshotTooLargeError is left as is: a 500, logged by the filter.
 */
function toHttpError(error: unknown): unknown {
  if (error instanceof RobotNotRegisteredError) {
    return new NotFoundException(error.message);
  }
  if (error instanceof LiveStateUnavailableError) {
    return new ServiceUnavailableException();
  }
  return error;
}

/**
 * Live robot state (openapi tag `live-state`), read from the Redis read model, read-only.
 * `GET /robots/live` must be mounted before the fleet module's `GET /robots/:robot_id`, which
 * would otherwise match it (Express 5 has no inline regex params): AppModule imports
 * LiveStateModule before FleetModule, and test/live-state.e2e-spec.ts checks the order.
 */
@Controller('robots')
export class LiveStateController {
  constructor(private readonly liveState: LiveStateService) {}

  @Roles(...ALL_ROLES)
  @Get('live')
  async list(@Query() query: ListLiveStatesQueryDto): Promise<LiveSnapshotResponse> {
    try {
      return toLiveSnapshotResponse(await this.liveState.list({ siteId: query.site_id }));
    } catch (error) {
      throw toHttpError(error);
    }
  }

  @Roles(...ALL_ROLES)
  @Get(':robot_id/live')
  async get(@Param() params: LiveRobotIdParams): Promise<RobotLiveStateResponse> {
    try {
      return toRobotLiveStateResponse(await this.liveState.get(params.robot_id));
    } catch (error) {
      throw toHttpError(error);
    }
  }
}
