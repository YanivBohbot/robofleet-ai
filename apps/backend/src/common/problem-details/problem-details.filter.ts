import { STATUS_CODES, type IncomingMessage } from 'node:http';

import {
  Catch,
  HttpException,
  HttpStatus,
  Logger,
  type ArgumentsHost,
  type ExceptionFilter,
} from '@nestjs/common';
import { HttpAdapterHost } from '@nestjs/core';

export const PROBLEM_CONTENT_TYPE = 'application/problem+json';

/**
 * RFC 9457 problem details. `type` stays `about:blank` until we publish problem-type URIs;
 * then `title` is the HTTP reason phrase (RFC 9457 §4.2.1). `correlation_id`, `errors` and
 * `checks` are extension members.
 */
export interface ProblemDetails {
  type: string;
  title: string;
  status: number;
  detail?: string;
  instance: string;
  correlation_id?: string;
  /** Field-level messages, e.g. from DTO validation. */
  errors?: string[];
  /** Per-dependency results of a failed health check (Terminus). */
  checks?: unknown;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

/** The parts of an HttpException body that are safe to show to the caller (4xx only). */
function clientDetail(exception: HttpException): Pick<ProblemDetails, 'detail' | 'errors'> {
  const body = exception.getResponse();
  if (typeof body === 'string') {
    return { detail: body };
  }
  if (isRecord(body)) {
    const message = body.message;
    if (Array.isArray(message)) {
      return { detail: 'The request is invalid.', errors: message.map(String) };
    }
    if (typeof message === 'string') {
      return { detail: message };
    }
  }
  return {};
}

/** Terminus throws a 503 whose body is the HealthCheckResult: keep its per-dependency details. */
function healthChecks(exception: HttpException): unknown {
  const body = exception.getResponse();
  return isRecord(body) && body.status === 'error' ? body.details : undefined;
}

/**
 * Global filter: every error leaves the API as `application/problem+json`. 4xx responses explain
 * what was wrong with the request. 5xx responses never expose internals (no message, no stack):
 * the error is logged server-side with the same correlation id the caller receives.
 */
@Catch()
export class ProblemDetailsFilter implements ExceptionFilter {
  private readonly logger = new Logger(ProblemDetailsFilter.name);

  constructor(private readonly adapterHost: HttpAdapterHost) {}

  catch(exception: unknown, host: ArgumentsHost): void {
    const { httpAdapter } = this.adapterHost;
    const http = host.switchToHttp();
    const request = http.getRequest<IncomingMessage>();
    const response: unknown = http.getResponse();

    const status =
      exception instanceof HttpException ? exception.getStatus() : HttpStatus.INTERNAL_SERVER_ERROR;

    // pino-http sets `req.id` to the correlation id before any route runs.
    const correlationId = typeof request.id === 'string' ? request.id : undefined;
    const path = String(httpAdapter.getRequestUrl(request)).split('?', 1)[0] ?? '/';

    const problem: ProblemDetails = {
      type: 'about:blank',
      title: STATUS_CODES[status] ?? 'Error',
      status,
      instance: path,
      ...(correlationId === undefined ? {} : { correlation_id: correlationId }),
    };

    if (exception instanceof HttpException && status < 500) {
      Object.assign(problem, clientDetail(exception));
    } else if (exception instanceof HttpException && status === 503) {
      const checks = healthChecks(exception);
      if (checks !== undefined) {
        problem.detail = 'One or more dependencies are unavailable.';
        problem.checks = checks;
      }
    }

    if (status >= 500 && status !== 503) {
      this.logger.error(
        { err: exception, status, path },
        'Unhandled error while processing the request',
      );
    }

    if (httpAdapter.isHeadersSent(response)) {
      return;
    }
    httpAdapter.setHeader(response, 'Content-Type', PROBLEM_CONTENT_TYPE);
    httpAdapter.reply(response, problem, status);
  }
}
