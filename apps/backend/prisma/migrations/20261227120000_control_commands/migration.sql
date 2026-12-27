-- CreateSchema
CREATE SCHEMA IF NOT EXISTS "control";

-- CreateEnum
CREATE TYPE "control"."CommandType" AS ENUM ('START_MISSION', 'CANCEL_MISSION', 'EMERGENCY_STOP', 'RESET_EMERGENCY_STOP');

-- CreateEnum
CREATE TYPE "control"."CommandResult" AS ENUM ('PENDING', 'ACCEPTED', 'REJECTED', 'NOT_CONFIRMED', 'NOT_CONNECTED', 'SUPERSEDED');

-- CreateTable
CREATE TABLE "control"."commands" (
    "command_id" UUID NOT NULL,
    "robot_id" TEXT NOT NULL,
    "type" "control"."CommandType" NOT NULL,
    "mission_id" UUID,
    "requested_by" UUID NOT NULL,
    "requested_at" TIMESTAMPTZ(3) NOT NULL,
    "result" "control"."CommandResult" NOT NULL,
    "reason" TEXT,
    "answered_at" TIMESTAMPTZ(3),

    CONSTRAINT "commands_pkey" PRIMARY KEY ("command_id")
);

-- CreateIndex
CREATE INDEX "commands_robot_id_requested_at_idx" ON "control"."commands"("robot_id", "requested_at" DESC);
