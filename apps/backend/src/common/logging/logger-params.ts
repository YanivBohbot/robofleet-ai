import type { IncomingMessage, ServerResponse } from 'node:http';

import type { Params } from 'nestjs-pino';
import { stdTimeFunctions, type DestinationStream } from 'pino';

import type { LogLevel } from '../../config/env.validation';
import { CORRELATION_ID_HEADER, resolveCorrelationId } from '../correlation/correlation-id';

/** Paths polled by Docker and orchestrators: logging every probe would drown the useful lines. */
const QUIET_PATH_PREFIX = '/health/';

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
    autoLogging: {
      ignore: (req: IncomingMessage) => req.url?.startsWith(QUIET_PATH_PREFIX) ?? false,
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
