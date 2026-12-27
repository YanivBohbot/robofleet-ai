import type { RobotConnection } from './ports';

/**
 * Which open connection holds which robot, in memory. A robot belongs to the connection whose
 * `hello` listed it last. This works for ONE backend process (ADR-0026, consequences): a second
 * replica would not see the robots connected to the first.
 */
export class RobotConnections {
  private readonly holders = new Map<
    string,
    { connection: RobotConnection; helloNumber: number }
  >();
  private lastHelloNumber = 0;

  /**
   * To call when a `hello` arrives. The registry lookup that follows is asynchronous, so two hellos
   * may finish in the wrong order: the number remembers which one arrived last.
   */
  nextHelloNumber(): number {
    this.lastHelloNumber += 1;
    return this.lastHelloNumber;
  }

  /** Does nothing when a more recent `hello` already took the robot. */
  attach(robotId: string, connection: RobotConnection, helloNumber: number): void {
    const holder = this.holders.get(robotId);
    if (holder !== undefined && holder.helloNumber > helloNumber) {
      return;
    }
    this.holders.set(robotId, { connection, helloNumber });
  }

  holderOf(robotId: string): RobotConnection | undefined {
    return this.holders.get(robotId)?.connection;
  }

  /** Forgets a closed connection. The robots that moved to another connection stay reachable. */
  release(connection: RobotConnection): void {
    for (const [robotId, holder] of this.holders) {
      if (holder.connection === connection) {
        this.holders.delete(robotId);
      }
    }
  }
}
