-- CreateSchema
CREATE SCHEMA IF NOT EXISTS "fleet";

-- CreateEnum
CREATE TYPE "fleet"."Capability" AS ENUM ('navigate', 'transport', 'inspect', 'monitor', 'charge_autonomously', 'manipulate');

-- CreateEnum
CREATE TYPE "fleet"."LifecycleState" AS ENUM ('ACTIVE', 'MAINTENANCE', 'DECOMMISSIONED');

-- CreateTable
CREATE TABLE "fleet"."robots" (
    "robot_id" TEXT NOT NULL,
    "serial_number" TEXT NOT NULL,
    "model" TEXT NOT NULL,
    "site_id" TEXT NOT NULL,
    "capabilities" "fleet"."Capability"[],
    "firmware_version" TEXT,
    "software_version" TEXT,
    "lifecycle_state" "fleet"."LifecycleState" NOT NULL,
    "registered_at" TIMESTAMPTZ(3) NOT NULL,

    CONSTRAINT "robots_pkey" PRIMARY KEY ("robot_id")
);

-- CreateIndex
CREATE UNIQUE INDEX "robots_serial_number_key" ON "fleet"."robots"("serial_number");
