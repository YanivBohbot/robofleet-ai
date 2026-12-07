import type { Robot } from '../domain/robot';

/**
 * Ports of the fleet module. The application layer depends on these interfaces only; the Prisma
 * adapter implements them and FleetModule wires them with the tokens below.
 */

export interface RobotListQuery {
  siteId?: string | undefined;
  model?: string | undefined;
  /** Keyset position: only robots whose robot_id sorts after this one. */
  afterRobotId?: string | undefined;
  /** Maximum number of robots to return. */
  take: number;
}

/** Robots in the `fleet` schema. The fleet module is its only writer. */
export interface RobotRepository {
  findById(robotId: string): Promise<Robot | null>;
  /**
   * Inserts the robot. Rejects with RobotAlreadyExistsError when its robot_id or serial_number is
   * already stored (including when a concurrent insert won the race).
   */
  create(robot: Robot): Promise<Robot>;
  /** Robots matching the filters, ordered by robot_id ascending. */
  list(query: RobotListQuery): Promise<Robot[]>;
}

/** Current time. A port so tests control registered_at. */
export type Clock = () => Date;

export const ROBOT_REPOSITORY = Symbol('ROBOT_REPOSITORY');
export const CLOCK = Symbol('CLOCK');
