-- Manual driving (ADR-0027). This migration only adds the enum values and uses none of them: PostgreSQL
-- does not allow a new value to be used in the transaction that adds it.

-- AlterEnum
ALTER TYPE "control"."CommandType" ADD VALUE 'START_MANUAL';
ALTER TYPE "control"."CommandType" ADD VALUE 'END_MANUAL';

-- AlterEnum
ALTER TYPE "mission"."MissionFailureReason" ADD VALUE 'manual_control_active';

-- AlterTable
ALTER TABLE "control"."commands" ADD COLUMN "session_id" UUID;
