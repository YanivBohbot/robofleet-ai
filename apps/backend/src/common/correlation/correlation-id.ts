import { randomUUID } from 'node:crypto';

/** HTTP header that carries the correlation id, in requests and in responses. */
export const CORRELATION_ID_HEADER = 'x-correlation-id';

/**
 * Accepted shape of a caller-supplied id. The header is untrusted input that ends up in every log
 * line and in error bodies, so only short, log-safe values are kept (no spaces, quotes or newlines).
 */
const CORRELATION_ID_PATTERN = /^[A-Za-z0-9._-]{1,64}$/;

/**
 * Returns the caller's correlation id when it is a single valid value, otherwise a new UUID.
 * A repeated header arrives as an array; it is treated as invalid rather than guessing.
 */
export function resolveCorrelationId(header: string | string[] | undefined): string {
  if (typeof header === 'string' && CORRELATION_ID_PATTERN.test(header)) {
    return header;
  }
  return randomUUID();
}
