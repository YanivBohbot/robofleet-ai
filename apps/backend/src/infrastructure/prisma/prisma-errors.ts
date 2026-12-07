import { Prisma } from './generated/client';

/**
 * True for a unique-constraint violation (primary key or @unique). Prisma 7.10.1 still maps the
 * driver adapter's `UniqueConstraintViolation` to PrismaClientKnownRequestError `P2002` (checked in
 * the runtime, and by test/backend.int-spec.ts against PostgreSQL). Match the code only: which
 * constraint fired (`meta.target`) depends on the race, e.g. the primary key or the serial index.
 */
export function isUniqueViolation(error: unknown): boolean {
  return error instanceof Prisma.PrismaClientKnownRequestError && error.code === 'P2002';
}
