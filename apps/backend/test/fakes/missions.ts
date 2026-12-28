import type {
  MissionChange,
  MissionCommands,
  MissionRepository,
  MissionRobots,
  RobotAnswer,
} from '../../src/modules/mission/application/ports';
import { MissionUnavailableError, RobotBusyError } from '../../src/modules/mission/domain/errors';
import { isFinal, type Mission, type MissionState } from '../../src/modules/mission/domain/mission';
import type { LiveRobot, RegisteredRobot } from '../../src/modules/mission/domain/robot-readiness';

/** In-memory MissionRepository with the same rules as the Prisma adapter and its unique index. */
export class InMemoryMissionRepository implements MissionRepository {
  readonly rows = new Map<string, Mission>();
  isDown = false;

  async create(mission: Mission): Promise<void> {
    await this.reach();
    if (this.activeOf(mission.robotId) !== undefined) {
      throw new RobotBusyError(mission.robotId);
    }
    this.rows.set(mission.missionId, { ...mission });
  }

  async find(missionId: string): Promise<Mission | null> {
    await this.reach();
    const row = this.rows.get(missionId);
    return row === undefined ? null : { ...row };
  }

  async list(query: { robotId?: string | undefined; limit: number }): Promise<Mission[]> {
    await this.reach();
    return [...this.rows.values()]
      .filter((row) => query.robotId === undefined || row.robotId === query.robotId)
      .sort((a, b) => b.createdAt.getTime() - a.createdAt.getTime())
      .slice(0, query.limit);
  }

  async findActive(robotIds: readonly string[]): Promise<Mission[]> {
    await this.reach();
    return robotIds.flatMap((robotId) => this.activeOf(robotId) ?? []).map((row) => ({ ...row }));
  }

  async change(
    missionId: string,
    from: readonly MissionState[],
    change: MissionChange,
  ): Promise<Mission | null> {
    await this.reach();
    const row = this.rows.get(missionId);
    if (row === undefined || !from.includes(row.state)) {
      return null;
    }
    Object.assign(row, change);
    return { ...row };
  }

  private activeOf(robotId: string): Mission | undefined {
    return [...this.rows.values()].find((row) => row.robotId === robotId && !isFinal(row.state));
  }

  private reach(): Promise<void> {
    return this.isDown
      ? Promise.reject(new MissionUnavailableError('The database did not answer.'))
      : Promise.resolve();
  }
}

export class FakeMissionRobots implements MissionRobots {
  registered: RegisteredRobot | null = { isActive: true, canNavigate: true };
  live: LiveRobot | Error = {
    connectivity: 'ONLINE',
    operationalStatus: 'IDLE',
    charging: false,
    batteryPercentage: 80,
  };

  findRegistered(): Promise<RegisteredRobot | null> {
    return Promise.resolve(this.registered);
  }

  readLive(): Promise<LiveRobot> {
    return this.live instanceof Error ? Promise.reject(this.live) : Promise.resolve(this.live);
  }
}

/** The robot's side: answers `answer`, after `beforeAnswer` (to play a race). */
export class FakeMissionCommands implements MissionCommands {
  readonly sent: [string, string][] = [];
  answer: RobotAnswer = { result: 'ACCEPTED' };
  /** The answer to a cancellation, when it differs from `answer`. */
  cancelAnswer: RobotAnswer | undefined;
  beforeAnswer: ((mission: Mission) => Promise<void> | void) | undefined;

  /** Emergency stops requested so far. A test raises it to play a stop. */
  stops = 0;

  stopCount(): number {
    return this.stops;
  }

  start(mission: Mission, stopCountAtRequest: number): Promise<RobotAnswer> {
    if (this.stops !== stopCountAtRequest) {
      return Promise.resolve({ result: 'SUPERSEDED' });
    }
    return this.send('start', mission);
  }

  cancel(mission: Mission): Promise<RobotAnswer> {
    return this.send('cancel', mission);
  }

  private async send(type: string, mission: Mission): Promise<RobotAnswer> {
    this.sent.push([type, mission.missionId]);
    await this.beforeAnswer?.(mission);
    return type === 'cancel' ? (this.cancelAnswer ?? this.answer) : this.answer;
  }
}
