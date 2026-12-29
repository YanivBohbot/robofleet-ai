import {
  ConflictException,
  HttpException,
  HttpStatus,
  NotFoundException,
  UnauthorizedException,
} from '@nestjs/common';

import type {
  AuthenticatedRequest,
  AuthenticatedUser,
} from '../../../../common/auth/authenticated-user';
import { ExplainedHttpException } from '../../../../common/problem-details/explained-http.exception';
import {
  CommandNotSentError,
  ManualControlRefusedError,
  RobotNotConfirmedError,
  RobotUnavailableError,
  TooManyRequestsError,
  UnknownRobotError,
} from '../../domain/errors';

/** Control domain errors to HTTP. Their messages are written for the operator. */
export function toHttpError(error: unknown): unknown {
  if (error instanceof UnknownRobotError) {
    return new NotFoundException(error.message);
  }
  if (error instanceof ManualControlRefusedError) {
    return new ConflictException(error.message);
  }
  if (error instanceof TooManyRequestsError) {
    return new HttpException(error.message, HttpStatus.TOO_MANY_REQUESTS);
  }
  if (error instanceof CommandNotSentError || error instanceof RobotUnavailableError) {
    return new ExplainedHttpException(HttpStatus.SERVICE_UNAVAILABLE, error.message);
  }
  if (error instanceof RobotNotConfirmedError) {
    return new ExplainedHttpException(HttpStatus.GATEWAY_TIMEOUT, error.message);
  }
  return error;
}

/** JwtAuthGuard sets `user` on every non-public route; its absence is a wiring bug: fail closed. */
export function callerOf(request: AuthenticatedRequest): AuthenticatedUser {
  if (request.user === undefined) {
    throw new UnauthorizedException();
  }
  return request.user;
}
