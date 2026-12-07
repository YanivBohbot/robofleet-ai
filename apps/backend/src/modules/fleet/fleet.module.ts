import { Module } from '@nestjs/common';

import { PRISMA_CLIENT, PrismaModule } from '../../infrastructure/prisma/prisma.module';
import { RobotsController } from './adapters/http/robots.controller';
import { PrismaRobotRepository, type FleetPrisma } from './adapters/prisma-robot.repository';
import { CLOCK, ROBOT_REPOSITORY, type Clock, type RobotRepository } from './application/ports';
import { RobotRegistryService } from './application/robot-registry.service';

/**
 * The robot registry (P1-07): register, list and get robots. Owns the `fleet` schema (single
 * writer). It does not import the auth module: routes declare their roles with the shared
 * decorators, and the global guards installed by AuthModule enforce them.
 */
@Module({
  imports: [PrismaModule],
  controllers: [RobotsController],
  providers: [
    {
      provide: ROBOT_REPOSITORY,
      inject: [PRISMA_CLIENT],
      // The shared client, seen through the fleet-only type: nothing in this module gets `user`.
      useFactory: (prisma: FleetPrisma) => new PrismaRobotRepository(prisma),
    },
    { provide: CLOCK, useValue: (() => new Date()) satisfies Clock },
    {
      provide: RobotRegistryService,
      inject: [ROBOT_REPOSITORY, CLOCK],
      useFactory: (robots: RobotRepository, clock: Clock) =>
        new RobotRegistryService(robots, clock),
    },
  ],
})
export class FleetModule {}
