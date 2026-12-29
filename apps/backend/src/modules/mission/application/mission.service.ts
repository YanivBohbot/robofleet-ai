import { randomUUID } from 'node:crypto';

import {
  MissionRefusedError,
  MissionUnavailableError,
  NotConfirmedError,
  NotFoundError,
} from '../domain/errors';
import { isFinal, statesLeadingTo, type FailureReason, type Mission } from '../domain/mission';
import { whyNotReady } from '../domain/robot-readiness';
import type {
  Clock,
  MissionChange,
  MissionCommands,
  MissionLogger,
  MissionRepository,
  MissionRequest,
  MissionRobots,
} from './ports';

/** The robot's reasons to refuse a start, in the operator's words. */
const REFUSALS = {
  outside_warehouse: 'the destination is outside the warehouse',
  emergency_stop_active: 'it is emergency stopped',
  low_battery: 'its battery is too low',
  charging_or_returning: 'it is charging or going back to its charger',
  another_mission_active: 'it is already on another mission',
  expired: 'the command arrived too late',
  invalid_command: 'it did not understand the command',
  unknown_robot: 'it does not know this robot',
  manual_control_active: 'someone is driving it by hand',
} satisfies Partial<Record<FailureReason, string>>;

type RefusalReason = keyof typeof REFUSALS;

function toRefusalReason(reason: string | null): RefusalReason {
  // `unknown_mission` or no reason at all make no sense for a start.
  return reason !== null && Object.hasOwn(REFUSALS, reason)
    ? (reason as RefusalReason)
    : 'invalid_command';
}

const NOT_SENT = 'The database did not answer, so the command was not sent to the robot.';

/**
 * What an operator does with missions (ADR-0026). The robot has the last word: the backend stores
 * what the robot answered, and never says that a robot started or stopped without its confirmation.
 */
export class MissionService {
  constructor(
    private readonly missions: MissionRepository,
    private readonly robots: MissionRobots,
    private readonly commands: MissionCommands,
    private readonly logger: MissionLogger,
    private readonly now: Clock,
  ) {}

  /** The mission is stored before the command is sent, so no robot moves without a record. */
  async create(request: MissionRequest): Promise<Mission> {
    const { robotId, target, requestedBy } = request;
    // Before any await: a stop requested from now on, even if it is reset meanwhile, drops this mission.
    const stopCountAtRequest = this.commands.stopCount(robotId);
    await this.checkRobot(robotId);
    const mission: Mission = {
      missionId: randomUUID(),
      robotId,
      target,
      state: 'ASSIGNED',
      failureReason: null,
      requestedBy,
      createdAt: this.now(),
      startedAt: null,
      endedAt: null,
    };
    await this.missions.create(mission);
    const answer = await this.commands.start(mission, stopCountAtRequest);
    switch (answer.result) {
      case 'ACCEPTED':
        return this.stopIfClosed(
          await this.changeStarted(mission, { state: 'IN_PROGRESS', startedAt: this.now() }),
        );
      case 'NOT_CONFIRMED':
        return this.stopIfClosed(await this.latest(mission));
      case 'REJECTED': {
        const reason = toRefusalReason(answer.reason);
        await this.failStart(mission, reason);
        throw new MissionRefusedError(`Robot ${robotId} refused the mission: ${REFUSALS[reason]}.`);
      }
      case 'SUPERSEDED':
        await this.failStart(mission, 'emergency_stop');
        throw new MissionRefusedError(
          'An emergency stop was requested meanwhile: the mission was not started.',
        );
      case 'NOT_CONNECTED':
        await this.failStart(mission, 'not_connected');
        throw new MissionUnavailableError(`Robot ${robotId} is not connected.`);
      case 'NOT_STORED':
        await this.failStart(mission, 'not_connected');
        throw new MissionUnavailableError(NOT_SENT);
    }
  }

  async cancel(missionId: string, requestedBy: string): Promise<Mission> {
    const mission = await this.get(missionId);
    if (isFinal(mission.state)) {
      throw alreadyEnded(mission);
    }
    const { robotId } = mission;
    const answer = await this.commands.cancel(mission, requestedBy);
    switch (answer.result) {
      case 'ACCEPTED':
        return this.markCancelled(mission, statesLeadingTo('CANCELLED'));
      case 'REJECTED':
        if (answer.reason === 'unknown_mission') {
          // Never confirmed: most likely the robot never had it. (If the confirmation was lost and the
          // mission has just ended, its real outcome is lost too.) If it was IN_PROGRESS, its end is on
          // its way.
          return this.markCancelled(mission, ['ASSIGNED']);
        }
        throw new MissionRefusedError(
          `Robot ${robotId} refused to cancel: ${answer.reason ?? 'no reason given'}.`,
        );
      case 'SUPERSEDED':
        throw new MissionRefusedError(
          'An emergency stop was requested meanwhile: it ends the mission.',
        );
      case 'NOT_CONNECTED':
        throw new MissionUnavailableError(
          `Robot ${robotId} is not connected: the mission was not cancelled.`,
        );
      case 'NOT_STORED':
        throw new MissionUnavailableError(NOT_SENT);
      case 'NOT_CONFIRMED':
        throw new NotConfirmedError(
          `Robot ${robotId} did not confirm in time. It may still be on its way.`,
        );
    }
  }

  async get(missionId: string): Promise<Mission> {
    const mission = await this.missions.find(missionId);
    if (mission === null) {
      throw new NotFoundError(`Mission ${missionId} does not exist.`);
    }
    return mission;
  }

  list(query: { robotId?: string | undefined; limit: number }): Promise<Mission[]> {
    return this.missions.list(query);
  }

  private async checkRobot(robotId: string): Promise<void> {
    const robot = await this.robots.findRegistered(robotId);
    if (robot === null) {
      throw new NotFoundError(`Robot ${robotId} is not registered.`);
    }
    const problem = whyNotReady(robot, await this.robots.readLive(robotId));
    if (problem !== null) {
      throw new MissionRefusedError(`Robot ${robotId} cannot take a mission: ${problem}.`);
    }
  }

  private async failStart(mission: Mission, failureReason: FailureReason): Promise<void> {
    await this.changeStarted(mission, { state: 'FAILED', failureReason, endedAt: this.now() });
  }

  /**
   * Stores the robot's answer to the start. The robot may have reported more in the meantime (even
   * the end of the mission): then its report stays, and is returned.
   *
   * The robot has already acted, so a database failure is logged and not thrown. The mission stays
   * ASSIGNED until the robot's next report repairs it.
   */
  private async changeStarted(mission: Mission, change: MissionChange): Promise<Mission> {
    const { missionId } = mission;
    try {
      const changed = await this.missions.change(missionId, ['ASSIGNED'], change);
      return changed ?? (await this.get(missionId));
    } catch (error) {
      this.logger.error(
        { err: error, mission_id: missionId, state: change.state },
        'Mission change not stored: the next report of the robot repairs it',
      );
      return mission;
    }
  }

  private async latest(mission: Mission): Promise<Mission> {
    try {
      return await this.get(mission.missionId);
    } catch (error) {
      this.logger.error({ err: error, mission_id: mission.missionId }, 'Mission not read again');
      return mission;
    }
  }

  /**
   * The start waits for the database before it is sent. Meanwhile, a cancellation or a `hello` can
   * close the mission because the robot does not have it yet. The robot then starts a mission that
   * is over here, and that nobody could cancel any more: tell it to give it up. Harmless when the
   * robot no longer has it.
   */
  private async stopIfClosed(mission: Mission): Promise<Mission> {
    const closedWithoutTheRobot =
      mission.state === 'CANCELLED' || mission.failureReason === 'lost_by_robot';
    if (closedWithoutTheRobot) {
      const { missionId, robotId, requestedBy } = mission;
      // The audit row names the creator of the mission, who did not ask for this one.
      this.logger.warn(
        { mission_id: missionId, robot_id: robotId },
        'Automatic cancellation: the mission was closed before the robot received it',
      );
      const answer = await this.commands.cancel(mission, requestedBy);
      const isStopped =
        answer.result === 'ACCEPTED' ||
        (answer.result === 'REJECTED' && answer.reason === 'unknown_mission');
      if (!isStopped) {
        this.logger.error(
          { mission_id: missionId, robot_id: robotId, result: answer.result },
          'The robot may still run a mission that is closed here',
        );
      }
    }
    return mission;
  }

  private async markCancelled(mission: Mission, from: Mission['state'][]): Promise<Mission> {
    const { missionId, robotId } = mission;
    const cancelled = await this.missions.change(missionId, from, {
      state: 'CANCELLED',
      endedAt: this.now(),
    });
    // Not changed: the robot's own report may have arrived first.
    const current = cancelled ?? (await this.get(missionId));
    if (current.state === 'CANCELLED') {
      return current;
    }
    if (isFinal(current.state)) {
      throw alreadyEnded(current);
    }
    throw new MissionRefusedError(
      `Robot ${robotId} no longer runs this mission. Its result will arrive shortly.`,
    );
  }
}

function alreadyEnded(mission: Mission): MissionRefusedError {
  return new MissionRefusedError(`The mission has already ended: ${mission.state}.`);
}
