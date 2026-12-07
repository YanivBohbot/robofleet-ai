/**
 * Prefix of every business endpoint (docs/contracts/openapi.yaml). Health stays at the root. Shared
 * kernel: bootstrap.ts mounts it, and controllers use it to build absolute `Location` headers.
 */
export const API_PREFIX = 'api/v1';
