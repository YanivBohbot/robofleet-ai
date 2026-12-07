import { RobotAlreadyExistsError } from '../../src/modules/fleet/domain/errors';
import type { Robot } from '../../src/modules/fleet/domain/robot';
import type { RobotListQuery, RobotRepository } from '../../src/modules/fleet/application/ports';

/**
 * In-memory RobotRepository with the same contract as the Prisma adapter: `create` rejects with
 * RobotAlreadyExistsError on an existing robot_id or serial, `list` is ordered by robot_id. Used by
 * the unit and in-process e2e tests (not wired in production).
 */
export class InMemoryRobotRepository implements RobotRepository {
  readonly robots = new Map<string, Robot>();

  /**
   * Test hook: called inside `create`, before the uniqueness check. Lets a test insert a competing
   * robot between the use case's read and its insert (the concurrent-registration race).
   */
  beforeCreate: (() => void) | undefined;

  findById(robotId: string): Promise<Robot | null> {
    return Promise.resolve(this.robots.get(robotId) ?? null);
  }

  create(robot: Robot): Promise<Robot> {
    this.beforeCreate?.();
    const taken = [...this.robots.values()].some(
      (r) => r.robotId === robot.robotId || r.serialNumber === robot.serialNumber,
    );
    if (taken) {
      return Promise.reject(new RobotAlreadyExistsError(robot.robotId));
    }
    this.robots.set(robot.robotId, robot);
    return Promise.resolve(robot);
  }

  list(query: RobotListQuery): Promise<Robot[]> {
    const page = [...this.robots.values()]
      .filter((r) => query.siteId === undefined || r.siteId === query.siteId)
      .filter((r) => query.model === undefined || r.model === query.model)
      .filter((r) => query.afterRobotId === undefined || r.robotId > query.afterRobotId)
      .sort((a, b) => (a.robotId < b.robotId ? -1 : a.robotId > b.robotId ? 1 : 0))
      .slice(0, query.take);
    return Promise.resolve(page);
  }
}
