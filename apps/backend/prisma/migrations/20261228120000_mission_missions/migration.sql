-- CreateSchema
CREATE SCHEMA IF NOT EXISTS "mission";

-- CreateEnum
CREATE TYPE "mission"."MissionState" AS ENUM ('ASSIGNED', 'IN_PROGRESS', 'COMPLETED', 'FAILED', 'CANCELLED');

-- CreateEnum
CREATE TYPE "mission"."MissionFailureReason" AS ENUM ('outside_warehouse', 'emergency_stop_active', 'low_battery', 'charging_or_returning', 'another_mission_active', 'expired', 'invalid_command', 'unknown_robot', 'emergency_stop', 'not_connected', 'lost_by_robot');

-- CreateTable
CREATE TABLE "mission"."missions" (
    "mission_id" UUID NOT NULL,
    "robot_id" TEXT NOT NULL,
    "target_x_m" DOUBLE PRECISION NOT NULL,
    "target_y_m" DOUBLE PRECISION NOT NULL,
    "state" "mission"."MissionState" NOT NULL,
    "failure_reason" "mission"."MissionFailureReason",
    "requested_by" UUID NOT NULL,
    "created_at" TIMESTAMPTZ(3) NOT NULL,
    "started_at" TIMESTAMPTZ(3),
    "ended_at" TIMESTAMPTZ(3),
    "version" INTEGER NOT NULL DEFAULT 1,

    CONSTRAINT "missions_pkey" PRIMARY KEY ("mission_id")
);

-- CreateIndex
CREATE INDEX "missions_robot_id_created_at_idx" ON "mission"."missions"("robot_id", "created_at" DESC);

-- CreateIndex
CREATE INDEX "missions_created_at_idx" ON "mission"."missions"("created_at" DESC);

-- Written by hand: at most one active mission per robot. Prisma cannot express a partial index
-- without a preview feature, and ignores this one (the drift check stays clean).
CREATE UNIQUE INDEX "missions_one_active_per_robot" ON "mission"."missions"("robot_id")
    WHERE "state" IN ('ASSIGNED', 'IN_PROGRESS');
