-- The simulator's own role (ADR-0011, 2026-12-30). This migration only adds the enum value:
-- PostgreSQL does not allow a new value to be used in the transaction that adds it. The next seed
-- gives it to simulator@robofleet.local.

-- AlterEnum
ALTER TYPE "identity"."Role" ADD VALUE 'SIMULATOR';
