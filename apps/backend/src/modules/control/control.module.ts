import {
  Logger,
  Module,
  type DynamicModule,
  type FactoryProvider,
  type ModuleMetadata,
} from '@nestjs/common';

import { PRISMA_CLIENT, PrismaModule } from '../../infrastructure/prisma/prisma.module';
import { RobotChannelGateway } from './adapters/channel/robot-channel.gateway';
import { EmergencyStopController } from './adapters/http/emergency-stop.controller';
import { ManualControlController } from './adapters/http/manual-control.controller';
import { PrismaCommandRepository, type ControlPrisma } from './adapters/prisma-command.repository';
import {
  COMMAND_REPOSITORY,
  CONTROL_CLOCK,
  CONTROL_REGISTERED_ROBOTS,
  CONTROL_TIMEOUTS,
  ROBOT_CHANNEL_ACCESS,
  type Clock,
  type CommandRepository,
  type ControlTimeouts,
  type RegisteredRobots,
  type RobotChannelAccess,
} from './application/ports';
import { ManualDrivingService } from './application/manual-driving.service';
import { RobotChannelService } from './application/robot-channel.service';
import { RobotCommandService } from './application/robot-command.service';
import { RobotConnections } from './application/robot-connections';

export interface ControlModuleOptions {
  /** The modules whose providers the two ports below inject (fleet and auth). */
  imports: NonNullable<ModuleMetadata['imports']>;
  registeredRobots: Omit<FactoryProvider<RegisteredRobots>, 'provide'>;
  channelAccess: Omit<FactoryProvider<RobotChannelAccess>, 'provide'>;
}

/** ADR-0026: a command is valid for 2 seconds. */
const TIMEOUTS: ControlTimeouts = { commandMs: 2_000, helloMs: 5_000, retryMs: 5_000 };

/**
 * The robot command channel and the emergency stop (ADR-0026), and manual driving (ADR-0027). Owns
 * the `control` schema (single writer). Kafka is not involved (ADR-0008).
 *
 * Exports, for the missions module through the composition root: RobotCommandService, to send
 * commands, and RobotChannelService, whose `setListener` receives what the robots report.
 */
@Module({})
export class ControlModule {
  static forRoot(options: ControlModuleOptions): DynamicModule {
    return {
      module: ControlModule,
      imports: [PrismaModule, ...options.imports],
      controllers: [EmergencyStopController, ManualControlController],
      providers: [
        { provide: CONTROL_REGISTERED_ROBOTS, ...options.registeredRobots },
        { provide: ROBOT_CHANNEL_ACCESS, ...options.channelAccess },
        { provide: CONTROL_CLOCK, useValue: (() => new Date()) satisfies Clock },
        { provide: CONTROL_TIMEOUTS, useValue: TIMEOUTS },
        {
          provide: COMMAND_REPOSITORY,
          inject: [PRISMA_CLIENT],
          useFactory: (prisma: ControlPrisma) => new PrismaCommandRepository(prisma),
        },
        RobotConnections,
        {
          provide: RobotCommandService,
          inject: [
            RobotConnections,
            COMMAND_REPOSITORY,
            CONTROL_REGISTERED_ROBOTS,
            CONTROL_TIMEOUTS,
            CONTROL_CLOCK,
          ],
          useFactory: (
            connections: RobotConnections,
            repository: CommandRepository,
            robots: RegisteredRobots,
            timeouts: ControlTimeouts,
            clock: Clock,
          ) =>
            new RobotCommandService(
              connections,
              repository,
              robots,
              new Logger(RobotCommandService.name),
              timeouts,
              clock,
            ),
        },
        {
          provide: ManualDrivingService,
          inject: [RobotConnections, RobotCommandService, CONTROL_CLOCK],
          useFactory: (
            connections: RobotConnections,
            commands: RobotCommandService,
            clock: Clock,
          ) =>
            new ManualDrivingService(
              connections,
              commands,
              new Logger(ManualDrivingService.name),
              clock,
            ),
        },
        {
          provide: RobotChannelService,
          inject: [
            RobotConnections,
            CONTROL_REGISTERED_ROBOTS,
            RobotCommandService,
            ManualDrivingService,
            CONTROL_TIMEOUTS,
            CONTROL_CLOCK,
          ],
          useFactory: (
            connections: RobotConnections,
            robots: RegisteredRobots,
            commands: RobotCommandService,
            driving: ManualDrivingService,
            timeouts: ControlTimeouts,
            clock: Clock,
          ) =>
            new RobotChannelService(
              connections,
              robots,
              commands,
              driving,
              new Logger(RobotChannelService.name),
              timeouts,
              clock,
            ),
        },
        RobotChannelGateway,
      ],
      exports: [RobotCommandService, RobotChannelService],
    };
  }
}
