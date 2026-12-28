import { Logger, type LoggerService } from '@nestjs/common';

import { withTimeout } from '../../../common/async/with-timeout';
import { isUniqueViolation } from '../../../infrastructure/prisma/prisma-errors';
import type { PrismaClient } from '../../../infrastructure/prisma/prisma.module';
import type { MissionChange, MissionRepository } from '../application/ports';
import { MissionUnavailableError, RobotBusyError } from '../domain/errors';
import type { FailureReason, Mission, MissionState } from '../domain/mission';

/** The mission module may only use its own `mission.missions` table (also checked by ESLint). */
export type MissionPrisma = Pick<PrismaClient, 'mission'>;

/** A database that hangs must not hold a request, nor the reports of a robot. */
export const MISSION_QUERY_TIMEOUT_MS = 2_000;

const ACTIVE_STATES: MissionState[] = ['ASSIGNED', 'IN_PROGRESS'];

/** A row of `mission.missions`. The Prisma enums and the domain unions are the same strings. */
interface MissionRow {
  missionId: string;
  robotId: string;
  targetXM: number;
  targetYM: number;
  state: MissionState;
  failureReason: FailureReason | null;
  requestedBy: string;
  createdAt: Date;
  startedAt: Date | null;
  endedAt: Date | null;
}

function toMission(row: MissionRow): Mission {
  return {
    missionId: row.missionId,
    robotId: row.robotId,
    target: { xM: row.targetXM, yM: row.targetYM },
    state: row.state,
    failureReason: row.failureReason,
    requestedBy: row.requestedBy,
    createdAt: row.createdAt,
    startedAt: row.startedAt,
    endedAt: row.endedAt,
  };
}

/** Missions in `mission.missions`. The mission module is the only writer of this schema. */
export class PrismaMissionRepository implements MissionRepository {
  constructor(
    private readonly prisma: MissionPrisma,
    private readonly logger: Pick<LoggerService, 'error'> = new Logger('MissionRepository'),
  ) {}

  async create(mission: Mission): Promise<void> {
    const { target, ...columns } = mission;
    try {
      await this.run(
        this.prisma.mission.create({
          data: { ...columns, targetXM: target.xM, targetYM: target.yM },
        }),
      );
    } catch (error) {
      // The partial index `missions_one_active_per_robot`: a mission id is random, so never the key.
      if (isUniqueViolation(error)) {
        throw new RobotBusyError(mission.robotId);
      }
      throw error;
    }
  }

  async find(missionId: string): Promise<Mission | null> {
    const row = await this.run(this.prisma.mission.findUnique({ where: { missionId } }));
    return row === null ? null : toMission(row);
  }

  async list(query: { robotId?: string | undefined; limit: number }): Promise<Mission[]> {
    const rows = await this.run(
      this.prisma.mission.findMany({
        where: query.robotId === undefined ? {} : { robotId: query.robotId },
        orderBy: [{ createdAt: 'desc' }, { missionId: 'desc' }],
        take: query.limit,
      }),
    );
    return rows.map(toMission);
  }

  async findActive(robotIds: readonly string[]): Promise<Mission[]> {
    const rows = await this.run(
      this.prisma.mission.findMany({
        where: { robotId: { in: [...robotIds] }, state: { in: ACTIVE_STATES } },
      }),
    );
    return rows.map(toMission);
  }

  async change(
    missionId: string,
    from: readonly MissionState[],
    change: MissionChange,
  ): Promise<Mission | null> {
    // One UPDATE with the expected states in its WHERE: of two writers, PostgreSQL lets one win.
    const [row] = await this.run(
      this.prisma.mission.updateManyAndReturn({
        where: { missionId, state: { in: [...from] } },
        data: { ...change, version: { increment: 1 } },
      }),
    );
    return row === undefined ? null : toMission(row);
  }

  private async run<T>(query: PromiseLike<T>): Promise<T> {
    try {
      return await withTimeout(query, MISSION_QUERY_TIMEOUT_MS);
    } catch (error) {
      if (isUniqueViolation(error)) {
        throw error;
      }
      this.logger.error({ err: error }, 'Mission query failed');
      throw new MissionUnavailableError('The database did not answer. Try again.', {
        cause: error,
      });
    }
  }
}
