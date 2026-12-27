import { ConfigService } from '@nestjs/config';

import { withTimeout } from '../common/async/with-timeout';
import type { AppConfig } from '../config/app-config';
import { TokenOwnerService } from '../modules/auth/application/token-owner.service';
import { AuthModule } from '../modules/auth/auth.module';
import { InvalidAccessTokenError, UnknownUserError } from '../modules/auth/domain/errors';
import type {
  ChannelAccessDecision,
  RobotChannelAccess,
} from '../modules/control/application/ports';
import type { ControlModuleOptions } from '../modules/control/control.module';
import { RobotRegistryService } from '../modules/fleet/application/robot-registry.service';
import { FleetModule } from '../modules/fleet/fleet.module';
import { FleetRegisteredRobots } from './fleet-registered-robots';

/**
 * Composition-root glue of the control module (ADR-0002): it declares two ports, and this file
 * implements them with the fleet registry and the auth module.
 */

/** A database that hangs must not leave a WebSocket upgrade without an answer. */
const ACCESS_CHECK_TIMEOUT_MS = 2_000;

/** Only the simulator's service account may open the robot channel (ADR-0026). */
export class SimulatorAccountAccess implements RobotChannelAccess {
  constructor(
    private readonly tokenOwner: Pick<TokenOwnerService, 'ownsToken'>,
    private readonly simulatorEmail: string,
    private readonly timeoutMs = ACCESS_CHECK_TIMEOUT_MS,
  ) {}

  async check(accessToken: string): Promise<ChannelAccessDecision> {
    try {
      const isSimulator = await withTimeout(
        this.tokenOwner.ownsToken(this.simulatorEmail, accessToken),
        this.timeoutMs,
      );
      return isSimulator ? 'ALLOWED' : 'FORBIDDEN';
    } catch (error) {
      if (error instanceof InvalidAccessTokenError || error instanceof UnknownUserError) {
        return 'UNAUTHENTICATED';
      }
      throw error;
    }
  }
}

/** ControlModule.forRoot options. */
export const controlWiring: ControlModuleOptions = {
  imports: [FleetModule, AuthModule],
  registeredRobots: {
    inject: [RobotRegistryService],
    useFactory: (registry: RobotRegistryService) => new FleetRegisteredRobots(registry),
  },
  channelAccess: {
    inject: [TokenOwnerService, ConfigService],
    useFactory: (tokenOwner: TokenOwnerService, config: AppConfig) =>
      new SimulatorAccountAccess(tokenOwner, config.get('ROBOT_CHANNEL_EMAIL', { infer: true })),
  },
};
