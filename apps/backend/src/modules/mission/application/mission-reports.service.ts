import {
  statesLeadingTo,
  type Mission,
  type MissionEnd,
  type RobotMissionReport,
} from '../domain/mission';
import type { Clock, MissionLogger, MissionRepository } from './ports';

/**
 * A robot writes its report a moment before the backend receives it. A mission this recent, and not
 * yet confirmed, may be missing from the report only because its start crossed it on the way. With a
 * slow database the start can leave even later: MissionService then cancels the mission on the robot
 * (stopIfClosed).
 */
export const IN_FLIGHT_MARGIN_MS = 3_000;

/**
 * What robots report on the command channel (it implements the control module's RobotListener, see
 * src/wiring/robot-missions.ts). Every call can be repeated: a final state never changes. A database
 * failure is thrown, and the channel calls again later.
 */
export class MissionReportsService {
  constructor(
    private readonly missions: MissionRepository,
    private readonly logger: MissionLogger,
    private readonly now: Clock,
  ) {}

  async missionFinished(end: MissionEnd & { robotId: string }): Promise<void> {
    const mission = await this.missions.find(end.missionId);
    if (mission?.robotId !== end.robotId) {
      this.logger.warn(
        { mission_id: end.missionId, robot_id: end.robotId },
        'End of a mission that this robot does not have: ignored',
      );
      return;
    }
    await this.close(end);
  }

  /** Repairs, after a cut, what the backend believes about the active mission of each robot. */
  async robotsReported(reports: readonly RobotMissionReport[], receivedAt: Date): Promise<void> {
    const active = await this.missions.findActive(reports.map((report) => report.robotId));
    const missionOf = new Map(active.map((mission) => [mission.robotId, mission]));
    for (const report of reports) {
      const mission = missionOf.get(report.robotId);
      if (report.activeMissionId !== null && report.activeMissionId !== mission?.missionId) {
        this.logger.warn(
          { robot_id: report.robotId, mission_id: report.activeMissionId },
          'The robot runs a mission that is not active here',
        );
      }
      if (mission !== undefined) {
        await this.repair(mission, report, receivedAt);
      }
    }
  }

  private async repair(
    mission: Mission,
    report: RobotMissionReport,
    receivedAt: Date,
  ): Promise<void> {
    const { missionId } = mission;
    if (report.activeMissionId === missionId) {
      // Only an ASSIGNED mission changes: its confirmation was lost.
      await this.missions.change(missionId, statesLeadingTo('IN_PROGRESS'), {
        state: 'IN_PROGRESS',
        startedAt: this.now(),
      });
    } else if (report.lastMission?.missionId === missionId) {
      await this.close(report.lastMission);
    } else if (!isInFlight(mission, receivedAt)) {
      // The simulator restarted, or never received the start.
      await this.missions.change(missionId, [mission.state], {
        state: 'FAILED',
        failureReason: 'lost_by_robot',
        endedAt: this.now(),
      });
    }
  }

  private async close(end: MissionEnd): Promise<void> {
    await this.missions.change(end.missionId, statesLeadingTo(end.outcome), {
      state: end.outcome,
      failureReason: end.outcome === 'FAILED' ? end.reason : null,
      endedAt: this.now(),
    });
  }
}

function isInFlight(mission: Mission, receivedAt: Date): boolean {
  if (mission.startedAt !== null) {
    // Confirmed: a report received later was written by a robot that had the mission. No margin, or
    // a simulator that restarts at once would leave the mission running for ever.
    return mission.startedAt.getTime() >= receivedAt.getTime();
  }
  return mission.createdAt.getTime() > receivedAt.getTime() - IN_FLIGHT_MARGIN_MS;
}
