import { RobotAlreadyExistsError, RobotConflictError, RobotNotFoundError } from '../domain/errors';
import {
  deriveRobotId,
  differingAttributes,
  type Robot,
  type RobotRegistration,
} from '../domain/robot';
import type { Clock, RobotRepository } from './ports';

export interface RegistrationResult {
  robot: Robot;
  /** true: a new robot (HTTP 201). false: an identical robot was already registered (HTTP 200). */
  created: boolean;
}

export interface ListRobotsInput {
  siteId?: string | undefined;
  model?: string | undefined;
  afterRobotId?: string | undefined;
  limit: number;
}

export interface RobotPage {
  items: Robot[];
  /** robot_id to continue after, or null on the last page. */
  nextAfter: string | null;
}

/**
 * Use cases of the robot registry: register (idempotent by robot_id), get, list (keyset pages).
 *
 * Registration: read, compare, insert. Two concurrent registrations of a new serial can both read
 * "absent"; the database's unique constraints let only one insert win, and the loser gets
 * RobotAlreadyExistsError from the repository. It then re-reads the winner and compares, exactly
 * as if it had arrived second: identical → idempotent result, different → conflict. Never a 500.
 */
export class RobotRegistryService {
  constructor(
    private readonly robots: RobotRepository,
    private readonly now: Clock,
  ) {}

  async register(registration: RobotRegistration): Promise<RegistrationResult> {
    const robotId = deriveRobotId(registration.serialNumber);
    const existing = await this.robots.findById(robotId);
    if (existing !== null) {
      return this.compare(existing, registration);
    }
    try {
      const robot = await this.robots.create({
        ...registration,
        capabilities: [...registration.capabilities],
        robotId,
        lifecycleState: 'ACTIVE',
        registeredAt: this.now(),
      });
      return { robot, created: true };
    } catch (error) {
      if (!(error instanceof RobotAlreadyExistsError)) {
        throw error;
      }
      const winner = await this.robots.findById(robotId);
      if (winner === null) {
        // The serial is unique and the id derives from it, so the winner has this robot_id.
        // Reaching this line means that invariant broke: fail loudly (500), do not guess.
        throw new Error(`Insert of ${robotId} conflicted, but no robot has that id`, {
          cause: error,
        });
      }
      return this.compare(winner, registration);
    }
  }

  async get(robotId: string): Promise<Robot> {
    const robot = await this.robots.findById(robotId);
    if (robot === null) {
      throw new RobotNotFoundError(robotId);
    }
    return robot;
  }

  /** One extra row tells whether another page exists, without a COUNT. */
  async list(input: ListRobotsInput): Promise<RobotPage> {
    const rows = await this.robots.list({
      siteId: input.siteId,
      model: input.model,
      afterRobotId: input.afterRobotId,
      take: input.limit + 1,
    });
    const items = rows.slice(0, input.limit);
    const last = items.at(-1);
    return {
      items,
      nextAfter: rows.length > input.limit && last !== undefined ? last.robotId : null,
    };
  }

  private compare(stored: Robot, registration: RobotRegistration): RegistrationResult {
    const fields = differingAttributes(stored, registration);
    if (fields.length > 0) {
      throw new RobotConflictError(stored.robotId, fields);
    }
    return { robot: stored, created: false };
  }
}
