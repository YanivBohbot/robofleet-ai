import type { IncomingMessage, ServerResponse } from 'node:http';

import type { Params } from 'nestjs-pino';
import { stdTimeFunctions, type DestinationStream } from 'pino';

import type { LogLevel } from '../../config/env.validation';
import { CORRELATION_ID_HEADER, resolveCorrelationId } from '../correlation/correlation-id';
import { API_PREFIX } from '../http/api-prefix';

/** Paths polled by Docker and orchestrators: logging every probe would drown the useful lines. */
const QUIET_PATH_PREFIX = '/health/';
/** Motion orders of manual driving (ADR-0027): 10 requests per second for each driver. */
const DRIVE_PATH = new RegExp(`^/${API_PREFIX}/robots/[^/]+/manual-control/[^/]+/drive$`);

/**
 * nestjs-pino settings. Each HTTP request gets a correlation id (from `x-correlation-id` when the
 * caller sent a valid one, else a new UUID). pino-http stores it as `req.id`, it is echoed in the
 * response header, and `customProps` copies it as `correlation_id` onto every log line written
 * while that request is handled. Lines logged outside a request (startup, shutdown) have none.
 *
 * @param destination Where JSON lines go. stdout by default; tests pass an in-memory stream.
 */
export function buildLoggerParams(level: LogLevel, destination?: DestinationStream): Params {
  const options = {
    level,
    name: 'robofleet-backend',
    timestamp: stdTimeFunctions.isoTime,
    genReqId: (req: IncomingMessage, res: ServerResponse): string => {
      const id = resolveCorrelationId(req.headers[CORRELATION_ID_HEADER]);
      res.setHeader(CORRELATION_ID_HEADER, id);
      return id;
    },
    customProps: (req: IncomingMessage) => ({ correlation_id: req.id }),
    // Runs when the status is known: a refused probe (403, request-source.ts) and a refused motion
    // order are logged, like any other request.
    customLogLevel: (req: IncomingMessage, res: ServerResponse, error?: Error) => {
      const path = req.url?.split('?')[0] ?? '';
      const quiet = path.startsWith(QUIET_PATH_PREFIX)
        ? res.statusCode !== 403
        : DRIVE_PATH.test(path) && res.statusCode < 400;
      return error === undefined && quiet ? ('silent' as const) : ('info' as const);
    },
    // Credentials must never reach the logs: Bearer tokens, cookies, and the login password and
    // issued token should a body ever be logged (pino-http does not log bodies by default).
    redact: {
      paths: [
        'req.headers.authorization',
        'req.headers.cookie',
        'res.headers["set-cookie"]',
        'req.body.password',
        'res.body.access_token',
      ],
      censor: '[REDACTED]',
    },
  };
  return { pinoHttp: destination === undefined ? options : [options, destination] };
}
