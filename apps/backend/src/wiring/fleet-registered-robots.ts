import { FleetModule } from '../modules/fleet/fleet.module';
import { RobotRegistryService } from '../modules/fleet/application/robot-registry.service';
import { RobotNotFoundError } from '../modules/fleet/domain/errors';
import type { RegisteredRobots as ControlRobots } from '../modules/control/application/ports';
import type {
  RegisteredRobotQuery,
  RegisteredRobots,
} from '../modules/live-state/application/ports';
import type { LiveStateModuleOptions } from '../modules/live-state/live-state.module';

/**
 * Composition-root glue between two modules (ADR-0002): a module never imports another one, so
 * the live-state module declares the RegisteredRobots port and this file, in the `app` layer,
 * implements it with the fleet registry's public use cases. Only robot_ids and booleans cross over;
 * no fleet type or error reaches live-state. The control module's port of the same name is
 * implemented here too (used by robot-control.ts).
 */

/** The registry's maximum page size (GET /robots `limit`), to walk the pages in few queries. */
export const FLEET_PAGE_SIZE = 200;

export class FleetRegisteredRobots implements RegisteredRobots, ControlRobots {
  constructor(private readonly registry: RobotRegistryService) {}

  /** Walks the registry's keyset pages until the last one, or until `limit` ids are collected. */
  async listIds(query: RegisteredRobotQuery): Promise<string[]> {
    const ids: string[] = [];
    let afterRobotId: string | undefined;
    while (ids.length < query.limit) {
      const page = await this.registry.list({
        siteId: query.siteId,
        afterRobotId,
        limit: Math.min(FLEET_PAGE_SIZE, query.limit - ids.length),
      });
      ids.push(...page.items.map((robot) => robot.robotId));
      if (page.nextAfter === null) {
        break;
      }
      afterRobotId = page.nextAfter;
    }
    return ids;
  }

  /** Reads the whole registry: a `hello` usually lists most of the fleet, and it is rare. */
  async registeredAmong(robotIds: readonly string[]): Promise<Set<string>> {
    const registered = new Set(await this.listIds({ limit: Number.MAX_SAFE_INTEGER }));
    return new Set(robotIds.filter((robotId) => registered.has(robotId)));
  }

  async isRegistered(robotId: string): Promise<boolean> {
    try {
      await this.registry.get(robotId);
      return true;
    } catch (error) {
      if (error instanceof RobotNotFoundError) {
        return false;
      }
      throw error;
    }
  }
}

/** LiveStateModule.forRoot options: the fleet module and the adapter above. */
export const liveStateWiring: LiveStateModuleOptions = {
  imports: [FleetModule],
  registeredRobots: {
    inject: [RobotRegistryService],
    useFactory: (registry: RobotRegistryService) => new FleetRegisteredRobots(registry),
  },
};
