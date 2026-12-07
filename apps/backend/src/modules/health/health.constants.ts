import type { Logger } from '@nestjs/common';

/** Upper bound for one dependency ping, so `/health/ready` always answers quickly. */
export const HEALTH_CHECK_TIMEOUT = '1s';

/**
 * Builds the `withFailureData` callback of a readiness check. The real error is logged server-side
 * (with the request's correlation id); the public response only says "unreachable". The endpoint is
 * unauthenticated, and driver errors can reveal hosts, user names or versions.
 */
export function hideFailure(logger: Logger, dependency: string) {
  return (error: unknown): { message: string } => {
    const reason = error instanceof Error ? error.message : String(error);
    logger.warn(`${dependency} readiness check failed: ${reason}`);
    return { message: 'unreachable' };
  };
}
