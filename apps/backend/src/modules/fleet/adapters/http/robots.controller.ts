import {
  BadRequestException,
  Body,
  ConflictException,
  Controller,
  Get,
  HttpStatus,
  NotFoundException,
  Param,
  Post,
  Query,
  Res,
} from '@nestjs/common';
import { HttpAdapterHost } from '@nestjs/core';

import { ALL_ROLES, Roles } from '../../../../common/auth/auth.decorators';
import { API_PREFIX } from '../../../../common/http/api-prefix';
import { RobotRegistryService } from '../../application/robot-registry.service';
import { RobotConflictError, RobotNotFoundError } from '../../domain/errors';
import { InvalidCursorError, decodeRobotCursor, encodeRobotCursor } from './robot-cursor';
import {
  ListRobotsQueryDto,
  RegisterRobotDto,
  RobotIdParams,
  toRegistration,
  toRobotResponse,
  type RobotPageResponse,
  type RobotResponse,
} from './robot.dto';

/**
 * Domain errors → HTTP (problem details through the global filter). Kept next to the only routes
 * that raise them, as AuthController does; a shared mapping can come with the second module.
 */
function toHttpError(error: unknown): unknown {
  if (error instanceof RobotNotFoundError) {
    return new NotFoundException(error.message);
  }
  if (error instanceof RobotConflictError) {
    return new ConflictException({
      message: error.message,
      errors: error.fields.map((field) => ({
        field,
        message: 'differs from the registered robot',
      })),
    });
  }
  return error;
}

/**
 * The robot registry (openapi tag `fleet`). Route order matters: Express 5 has no inline regex
 * params, so `:robot_id` also matches `GET /robots/live` (P1-11). That route must be mounted first:
 * Nest mounts modules in scan order, so its module is imported before FleetModule in AppModule.
 */
@Controller('robots')
export class RobotsController {
  constructor(
    private readonly registry: RobotRegistryService,
    private readonly adapterHost: HttpAdapterHost,
  ) {}

  /**
   * Idempotent by robot_id: 201 + Location for a new robot, 200 with the stored robot for an
   * identical re-registration, 409 otherwise. The status depends on the outcome, so the handler
   * replies itself (`@Res()`): with `passthrough`, Nest would overwrite it with the route default.
   *
   * Caution: with `@Res()` Nest does not send the return value, so a response-mapping interceptor
   * (e.g. a global serializer or envelope added later) does NOT apply to this handler's body. Guards,
   * pipes and exception filters still run. Any such interceptor must be mirrored here by hand.
   */
  @Roles('ADMIN', 'SIMULATOR')
  @Post()
  async register(@Body() body: RegisterRobotDto, @Res() response: unknown): Promise<void> {
    let result;
    try {
      result = await this.registry.register(toRegistration(body));
    } catch (error) {
      throw toHttpError(error);
    }
    const { httpAdapter } = this.adapterHost;
    if (result.created) {
      httpAdapter.setHeader(response, 'Location', `/${API_PREFIX}/robots/${result.robot.robotId}`);
    }
    httpAdapter.reply(
      response,
      toRobotResponse(result.robot),
      result.created ? HttpStatus.CREATED : HttpStatus.OK,
    );
  }

  @Roles(...ALL_ROLES)
  @Get()
  async list(@Query() query: ListRobotsQueryDto): Promise<RobotPageResponse> {
    let afterRobotId: string | undefined;
    if (query.cursor !== undefined) {
      try {
        afterRobotId = decodeRobotCursor(query.cursor);
      } catch (error) {
        if (error instanceof InvalidCursorError) {
          throw new BadRequestException({
            message: 'The request is invalid.',
            errors: [{ field: 'cursor', message: error.message }],
          });
        }
        throw error;
      }
    }
    const page = await this.registry.list({
      siteId: query.site_id,
      model: query.model,
      afterRobotId,
      limit: query.limit,
    });
    return {
      items: page.items.map(toRobotResponse),
      next_cursor: page.nextAfter === null ? null : encodeRobotCursor(page.nextAfter),
    };
  }

  @Roles(...ALL_ROLES)
  @Get(':robot_id')
  async get(@Param() params: RobotIdParams): Promise<RobotResponse> {
    try {
      return toRobotResponse(await this.registry.get(params.robot_id));
    } catch (error) {
      throw toHttpError(error);
    }
  }
}
