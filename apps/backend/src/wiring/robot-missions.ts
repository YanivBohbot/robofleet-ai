import { Injectable, Logger, type LoggerService, type OnModuleInit } from '@nestjs/common';

import { withTimeout } from '../common/async/with-timeout';
import { RobotChannelService } from '../modules/control/application/robot-channel.service';
import { RobotCommandService } from '../modules/control/application/robot-command.service';
import { ControlModule } from '../modules/control/control.module';
import { CommandNotSentError } from '../modules/control/domain/errors';
import type { RobotCommand } from '../modules/control/domain/robot-command';
import { RobotRegistryService } from '../modules/fleet/application/robot-registry.service';
import { RobotNotFoundError } from '../modules/fleet/domain/errors';
import { FleetModule } from '../modules/fleet/fleet.module';
import { LiveStateService } from '../modules/live-state/application/live-state.service';
import { LiveStateModule } from '../modules/live-state/live-state.module';
import { MissionReportsService } from '../modules/mission/application/mission-reports.service';
import type {
  MissionCommands,
  MissionRobots,
  RobotAnswer,
} from '../modules/mission/application/ports';
import { MissionUnavailableError } from '../modules/mission/domain/errors';
import type { Mission } from '../modules/mission/domain/mission';
import type { LiveRobot, RegisteredRobot } from '../modules/mission/domain/robot-readiness';
import type { MissionModuleOptions } from '../modules/mission/mission.module';
import { liveStateWiring } from './fleet-registered-robots';
import { controlWiring } from './robot-control';

/**
 * Composition-root glue of the mission module (ADR-0002): it declares two ports, and this file
 * implements them with the fleet, live-state and control modules.
 */

/**
 * One object for each of these modules, imported by AppModule AND by the mission module. Nest makes
 * one instance per object: a second `forRoot` call would create a second memory of connections and
 * emergency stops, and a stop would no longer overtake a mission.
 */
export const liveStateModule = LiveStateModule.forRoot(liveStateWiring);
export const controlModule = ControlModule.forRoot(controlWiring);

/** A store that hangs must not hold the operator's request. */
const READ_TIMEOUT_MS = 2_000;

export class FleetMissionRobots implements MissionRobots {
  constructor(
    private readonly registry: Pick<RobotRegistryService, 'get'>,
    private readonly liveState: Pick<LiveStateService, 'get'>,
    private readonly logger: Pick<LoggerService, 'error'> = new Logger(FleetMissionRobots.name),
    private readonly timeoutMs = READ_TIMEOUT_MS,
  ) {}

  async findRegistered(robotId: string): Promise<RegisteredRobot | null> {
    try {
      const robot = await withTimeout(this.registry.get(robotId), this.timeoutMs);
      return {
        isActive: robot.lifecycleState === 'ACTIVE',
        canNavigate: robot.capabilities.includes('navigate'),
      };
    } catch (error) {
      if (error instanceof RobotNotFoundError) {
        return null;
      }
      throw this.unavailable(error, 'The robot registry did not answer. Try again.');
    }
  }

  async readLive(robotId: string): Promise<LiveRobot> {
    try {
      return await withTimeout(this.liveState.get(robotId), this.timeoutMs);
    } catch (error) {
      throw this.unavailable(error, 'The live state of the robot is not available. Try again.');
    }
  }

  private unavailable(error: unknown, message: string): MissionUnavailableError {
    this.logger.error({ err: error }, 'Mission not created: a store did not answer');
    return new MissionUnavailableError(message, { cause: error });
  }
}

export class ControlMissionCommands implements MissionCommands {
  constructor(private readonly commands: Pick<RobotCommandService, 'send' | 'stopCount'>) {}

  stopCount(robotId: string): number {
    return this.commands.stopCount(robotId);
  }

  start(mission: Mission, stopCountAtRequest: number): Promise<RobotAnswer> {
    const { missionId, target, requestedBy } = mission;
    return this.send(
      mission,
      { type: 'START_MISSION', missionId, target },
      requestedBy,
      stopCountAtRequest,
    );
  }

  cancel(mission: Mission, requestedBy: string): Promise<RobotAnswer> {
    return this.send(
      mission,
      { type: 'CANCEL_MISSION', missionId: mission.missionId },
      requestedBy,
    );
  }

  private async send(
    mission: Mission,
    command: RobotCommand,
    requestedBy: string,
    stopCountAtRequest?: number,
  ): Promise<RobotAnswer> {
    try {
      return await this.commands.send(mission.robotId, command, requestedBy, stopCountAtRequest);
    } catch (error) {
      if (error instanceof CommandNotSentError) {
        return { result: 'NOT_STORED' };
      }
      throw error;
    }
  }
}

/** MissionModule.forRoot options. */
export const missionWiring: MissionModuleOptions = {
  imports: [FleetModule, liveStateModule, controlModule],
  robots: {
    inject: [RobotRegistryService, LiveStateService],
    useFactory: (registry: RobotRegistryService, liveState: LiveStateService) =>
      new FleetMissionRobots(registry, liveState),
  },
  commands: {
    inject: [RobotCommandService],
    useFactory: (commands: RobotCommandService) => new ControlMissionCommands(commands),
  },
};

/**
 * Tells the missions what the robots report. Nest runs `onModuleInit` before the server accepts any
 * connection, so no report is lost.
 */
@Injectable()
export class RobotReportsToMissions implements OnModuleInit {
  constructor(
    private readonly channel: RobotChannelService,
    private readonly reports: MissionReportsService,
  ) {}

  onModuleInit(): void {
    this.channel.setListener(this.reports);
  }
}
