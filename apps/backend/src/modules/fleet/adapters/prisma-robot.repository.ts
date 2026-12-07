import { isUniqueViolation } from '../../../infrastructure/prisma/prisma-errors';
import type { PrismaClient } from '../../../infrastructure/prisma/prisma.module';
import type { RobotListQuery, RobotRepository } from '../application/ports';
import { RobotAlreadyExistsError } from '../domain/errors';
import type { Robot } from '../domain/robot';

/**
 * The only part of the shared Prisma Client the fleet module may use: its own `fleet.robots` table.
 * The `identity` tables belong to the auth module; the type keeps them out of reach here, and an
 * ESLint rule (eslint.config.mjs) forbids `prisma.user` in fleet code.
 */
export type FleetPrisma = Pick<PrismaClient, 'robot'>;

/**
 * Robots in `fleet.robots`. The Prisma enums (`Capability`, `LifecycleState`) and the domain unions
 * are the same strings, and both directions of this mapping are type-checked.
 */
export class PrismaRobotRepository implements RobotRepository {
  constructor(private readonly prisma: FleetPrisma) {}

  findById(robotId: string): Promise<Robot | null> {
    return this.prisma.robot.findUnique({ where: { robotId } });
  }

  async create(robot: Robot): Promise<Robot> {
    try {
      return await this.prisma.robot.create({
        data: { ...robot, capabilities: [...robot.capabilities] },
      });
    } catch (error) {
      // Same robot_id (primary key) or same serial_number (unique index): someone registered it
      // first, possibly a concurrent request. The use case re-reads and compares.
      if (isUniqueViolation(error)) {
        throw new RobotAlreadyExistsError(robot.robotId);
      }
      throw error;
    }
  }

  list(query: RobotListQuery): Promise<Robot[]> {
    return this.prisma.robot.findMany({
      where: {
        ...(query.siteId === undefined ? {} : { siteId: query.siteId }),
        ...(query.model === undefined ? {} : { model: query.model }),
        ...(query.afterRobotId === undefined ? {} : { robotId: { gt: query.afterRobotId } }),
      },
      orderBy: { robotId: 'asc' },
      take: query.take,
    });
  }
}
