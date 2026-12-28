import {
  Logger,
  Module,
  type DynamicModule,
  type FactoryProvider,
  type ModuleMetadata,
} from '@nestjs/common';

import { PRISMA_CLIENT, PrismaModule } from '../../infrastructure/prisma/prisma.module';
import { MissionsController } from './adapters/http/missions.controller';
import { PrismaMissionRepository, type MissionPrisma } from './adapters/prisma-mission.repository';
import { MissionReportsService } from './application/mission-reports.service';
import { MissionService } from './application/mission.service';
import {
  MISSION_CLOCK,
  MISSION_COMMANDS,
  MISSION_REPOSITORY,
  MISSION_ROBOTS,
  type Clock,
  type MissionCommands,
  type MissionRepository,
  type MissionRobots,
} from './application/ports';

export interface MissionModuleOptions {
  /** The modules whose providers the two ports below inject (fleet, live state and control). */
  imports: NonNullable<ModuleMetadata['imports']>;
  robots: Omit<FactoryProvider<MissionRobots>, 'provide'>;
  commands: Omit<FactoryProvider<MissionCommands>, 'provide'>;
}

/**
 * Missions: send a robot to a point, follow and cancel it (ADR-0026). Owns the `mission` schema
 * (single writer). Exports MissionReportsService, which the composition root connects to the robot
 * channel.
 */
@Module({})
export class MissionModule {
  static forRoot(options: MissionModuleOptions): DynamicModule {
    return {
      module: MissionModule,
      imports: [PrismaModule, ...options.imports],
      controllers: [MissionsController],
      providers: [
        { provide: MISSION_ROBOTS, ...options.robots },
        { provide: MISSION_COMMANDS, ...options.commands },
        { provide: MISSION_CLOCK, useValue: (() => new Date()) satisfies Clock },
        {
          provide: MISSION_REPOSITORY,
          inject: [PRISMA_CLIENT],
          useFactory: (prisma: MissionPrisma) => new PrismaMissionRepository(prisma),
        },
        {
          provide: MissionService,
          inject: [MISSION_REPOSITORY, MISSION_ROBOTS, MISSION_COMMANDS, MISSION_CLOCK],
          useFactory: (
            missions: MissionRepository,
            robots: MissionRobots,
            commands: MissionCommands,
            clock: Clock,
          ) =>
            new MissionService(missions, robots, commands, new Logger(MissionService.name), clock),
        },
        {
          provide: MissionReportsService,
          inject: [MISSION_REPOSITORY, MISSION_CLOCK],
          useFactory: (missions: MissionRepository, clock: Clock) =>
            new MissionReportsService(missions, new Logger(MissionReportsService.name), clock),
        },
      ],
      exports: [MissionReportsService],
    };
  }
}
