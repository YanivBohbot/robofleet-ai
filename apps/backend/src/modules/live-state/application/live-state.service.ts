import { LiveSnapshotTooLargeError, RobotNotRegisteredError } from '../domain/errors';
import { toRobotLiveState, type RobotLiveState } from '../domain/live-state';
import type { Clock, LiveStateReader, RegisteredRobots } from './ports';

/**
 * Upper bound of one snapshot. The PRD's largest load test is 1,000 robots; 2,000 leaves room
 * while keeping one response and one Redis pipeline bounded. Past it the request fails (never a
 * silently truncated snapshot): the endpoint will need pagination first.
 */
export const MAX_LIVE_SNAPSHOT_ROBOTS = 2_000;

export interface ListLiveStatesInput {
  siteId?: string | undefined;
}

export interface LiveSnapshot {
  items: RobotLiveState[];
  generatedAt: Date;
}

/**
 * Use cases of the live robot state (read side only). The registry decides which robots exist;
 * Redis only says what was last seen of them. A registered robot without a usable hash is UNKNOWN.
 * Eventually consistent: values are as fresh as the telemetry worker's last write, and an ONLINE
 * robot that the worker stopped updating is reported as STALE.
 */
export class LiveStateService {
  constructor(
    private readonly registered: RegisteredRobots,
    private readonly reader: LiveStateReader,
    private readonly now: Clock,
  ) {}

  async list(input: ListLiveStatesInput): Promise<LiveSnapshot> {
    // One more than the cap tells whether the cap was exceeded, without a COUNT.
    const robotIds = await this.registered.listIds({
      siteId: input.siteId,
      limit: MAX_LIVE_SNAPSHOT_ROBOTS + 1,
    });
    if (robotIds.length > MAX_LIVE_SNAPSHOT_ROBOTS) {
      throw new LiveSnapshotTooLargeError(MAX_LIVE_SNAPSHOT_ROBOTS);
    }
    const hashes = await this.reader.readMany(robotIds);
    const now = this.now();
    return {
      items: robotIds.map((id) => toRobotLiveState(id, hashes.get(id) ?? null, now)),
      generatedAt: now,
    };
  }

  async get(robotId: string): Promise<RobotLiveState> {
    if (!(await this.registered.isRegistered(robotId))) {
      throw new RobotNotRegisteredError(robotId);
    }
    const hashes = await this.reader.readMany([robotId]);
    return toRobotLiveState(robotId, hashes.get(robotId) ?? null, this.now());
  }
}
