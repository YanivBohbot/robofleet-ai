import type { AuthenticatedUser } from '../../../common/auth/authenticated-user';
import {
  SESSION_END_TEXT,
  addRecent,
  mayReplace,
  newSession,
  refusalText,
  type DrivingSession,
  type SessionEnd,
} from '../domain/driving-session';
import {
  CommandNotSentError,
  ManualControlRefusedError,
  RobotNotConfirmedError,
  RobotUnavailableError,
} from '../domain/errors';
import { toDriveMessage, type DriveOrder } from '../domain/robot-command';
import type { DrivingReport } from '../domain/robot-message';
import type { Clock, ControlLogger } from './ports';
import type { CommandOutcome, RobotCommandService } from './robot-command.service';
import type { RobotConnections } from './robot-connections';

/** Without a forwarded order, or without a report of the robot, for this long, a session is over. */
const MAX_SILENCE_MS = 5_000;
/** The robot ignores an order that reaches it later than this. */
const ORDER_VALIDITY_MS = 500;
/** Three times what the dashboard sends. */
const MAX_ORDERS_PER_SECOND = 30;
/** Takes and releases of one user: each one is a command and a database row. */
const MAX_REQUESTS = 10;
const REQUESTS_WINDOW_MS = 10_000;

const STOPS_BY_ITSELF = 'It stops by itself after 0.3 s without orders, and waits there.';

/**
 * Who drives which robot by hand (ADR-0027), in the memory of this process: one driver per robot.
 * The robot protects itself. This class only decides whose orders it receives, and never invents,
 * repeats or renumbers one.
 *
 * Nothing here runs on a timer: every access first checks whether the session is still alive.
 */
export class ManualDrivingService {
  /** The last session of each robot. It stays here after its end, to tell its driver why. */
  private readonly sessions = new Map<string, DrivingSession>();
  /** The session before it, for the same reason. */
  private readonly replacedSessions = new Map<string, DrivingSession>();
  /** Sent to the robot, or about to be: it reserves the robot. */
  private readonly startingSessions = new Map<string, DrivingSession>();
  /** Per user, when they last took or released control. */
  private readonly recentRequestsMs = new Map<string, number[]>();

  constructor(
    private readonly connections: RobotConnections,
    private readonly commands: Pick<RobotCommandService, 'send' | 'stopCount'>,
    private readonly logger: ControlLogger,
    private readonly now: Clock,
  ) {}

  /** Gives control to this user, and returns the id of the session. */
  async take(robotId: string, driver: AuthenticatedUser): Promise<string> {
    this.checkRequestRate(driver.id);
    // No await before the reservation: of two simultaneous requests, only one can make it.
    this.checkIsFree(robotId, driver);
    const stopCount = this.commands.stopCount(robotId);
    const session = newSession(robotId, driver, stopCount, this.now().getTime());
    this.startingSessions.set(robotId, session);
    let outcome: CommandOutcome;
    try {
      outcome = await this.commands.send(
        robotId,
        { type: 'START_MANUAL', sessionId: session.sessionId },
        driver.id,
      );
    } finally {
      this.startingSessions.delete(robotId);
    }
    // No await from here on: nobody can take the robot between the reservation and the activation.
    switch (outcome.result) {
      case 'ACCEPTED':
        this.activate(session);
        return session.sessionId;
      case 'REJECTED':
        throw new ManualControlRefusedError(
          `Robot ${robotId} cannot be driven by hand: ${refusalText(outcome.reason)}.`,
        );
      case 'SUPERSEDED':
        throw new ManualControlRefusedError(
          'An emergency stop was requested meanwhile: you did not take control.',
        );
      case 'NOT_CONNECTED':
        throw new RobotUnavailableError(`Robot ${robotId} is not connected.`);
      case 'NOT_CONFIRMED':
        // Nothing more is sent. If the robot did start, it stands still, and ends that session after
        // 5 s. An END_MANUAL would send it on patrol instead, with nobody in control.
        throw new RobotNotConfirmedError(
          `Robot ${robotId} did not confirm in time: you do not have control. If it received the ` +
            'request, it stands still and may refuse missions for 5 seconds. Try again.',
        );
    }
  }

  /**
   * Sends one motion order, and returns the last state the robot reported (null before the first).
   * Synchronous on purpose: no database and no waiting between the request and the robot.
   */
  drive(
    robotId: string,
    sessionId: string,
    userId: string,
    order: DriveOrder,
  ): DrivingReport | null {
    const session = this.findOwn(robotId, sessionId, userId);
    this.endIfSilentOrStopped(session);
    if (session.end !== null) {
      throw new ManualControlRefusedError(
        `You no longer drive robot ${robotId}: ${SESSION_END_TEXT[session.end]}.`,
      );
    }
    const nowMs = this.now().getTime();
    session.recentOrdersMs = addRecent(session.recentOrdersMs, nowMs, 1_000, MAX_ORDERS_PER_SECOND);
    // Two HTTP requests can cross. An order overtaken by a newer one is not an error, just useless.
    if (order.sequence > session.lastSequence) {
      this.forward(session, order);
    }
    return session.latestReport;
  }

  /**
   * Gives the robot back. The robot is asked even when the session has already ended here: only the
   * robot knows, and a release that failed can be tried again.
   */
  async release(robotId: string, sessionId: string, userId: string): Promise<void> {
    const session = this.findOwn(robotId, sessionId, userId);
    // First of all: no order may follow the release, whatever happens to it.
    this.end(session, 'released');
    this.checkRequestRate(userId);
    let outcome: CommandOutcome;
    try {
      outcome = await this.commands.send(
        robotId,
        { type: 'END_MANUAL', sessionId: session.sessionId },
        userId,
      );
    } catch (error) {
      if (error instanceof CommandNotSentError) {
        throw new RobotUnavailableError(`${error.message} ${STOPS_BY_ITSELF}`, { cause: error });
      }
      throw error;
    }
    switch (outcome.result) {
      case 'ACCEPTED':
        return;
      case 'REJECTED':
        if (outcome.reason === 'unknown_session') {
          return; // Already over on the robot.
        }
        throw new ManualControlRefusedError(
          `Robot ${robotId} refused to end the session: ${refusalText(outcome.reason)}. ${STOPS_BY_ITSELF}`,
        );
      case 'SUPERSEDED':
        throw new ManualControlRefusedError(
          'An emergency stop was requested meanwhile: it ends the driving session.',
        );
      case 'NOT_CONNECTED':
        throw new RobotUnavailableError(`Robot ${robotId} is not connected. ${STOPS_BY_ITSELF}`);
      case 'NOT_CONFIRMED':
        throw new RobotNotConfirmedError(
          `Robot ${robotId} did not confirm in time. It may be moving on its own again.`,
        );
    }
  }

  /**
   * A `driving_state` from the connection that holds the robot (checked by RobotChannelService). It
   * can be about the current session, the one it replaced, or one whose start is still being stored.
   */
  receiveState(report: DrivingReport): void {
    const { robotId, sessionId } = report;
    const starting = this.startingSessions.get(robotId);
    const session = starting?.sessionId === sessionId ? starting : this.find(robotId, sessionId);
    if (session === undefined) {
      return; // No log line: up to 10 per second.
    }
    if (session !== starting) {
      this.endIfSilentOrStopped(session); // First: a late report must not revive a session.
    }
    session.latestReport = report;
    session.lastReportMs = this.now().getTime();
    if (report.state === 'ENDED') {
      this.end(session, report.endReason ?? 'lost_by_robot');
    }
  }

  private checkIsFree(robotId: string, user: AuthenticatedUser): void {
    if (this.startingSessions.has(robotId)) {
      throw new ManualControlRefusedError(
        `Someone is taking control of robot ${robotId} right now. Try again.`,
      );
    }
    const session = this.sessions.get(robotId);
    if (session === undefined) {
      return;
    }
    this.endIfSilentOrStopped(session);
    if (session.end === null && !mayReplace(user, session.driver)) {
      throw new ManualControlRefusedError(`Robot ${robotId} is already driven by another user.`);
    }
  }

  /**
   * The robot accepted. That was a moment ago, because the answer is stored first: the session may
   * already be over, and then it never starts here.
   */
  private activate(session: DrivingSession): void {
    const { robotId } = session;
    const previous = this.sessions.get(robotId);
    if (previous !== undefined) {
      this.end(previous, 'replaced');
    }
    session.lastOrderMs = session.lastReportMs = this.now().getTime();
    this.endIfSilentOrStopped(session);
    if (session.end !== null) {
      throw new ManualControlRefusedError(
        `Control of robot ${robotId} ended at once: ${SESSION_END_TEXT[session.end]}.`,
      );
    }
    this.sessions.set(robotId, session);
    if (previous !== undefined) {
      this.replacedSessions.set(robotId, previous);
    }
  }

  private forward(session: DrivingSession, order: DriveOrder): void {
    const { robotId, sessionId } = session;
    const connection = this.connections.holderOf(robotId);
    if (connection === undefined) {
      throw new RobotUnavailableError(
        `Robot ${robotId} is not connected: the order was not sent. ${STOPS_BY_ITSELF}`,
      );
    }
    const nowMs = this.now().getTime();
    const expiresAt = new Date(nowMs + ORDER_VALIDITY_MS);
    connection.send(toDriveMessage({ robotId, sessionId, order, expiresAt }));
    // After the sending: an order that did not leave keeps no session alive.
    session.lastSequence = order.sequence;
    session.lastOrderMs = nowMs;
  }

  /** Otherwise a user could hold a robot by taking it again and again, and fill the audit table. */
  private checkRequestRate(userId: string): void {
    const nowMs = this.now().getTime();
    for (const [id, requestsMs] of this.recentRequestsMs) {
      if (nowMs - (requestsMs.at(-1) ?? 0) >= REQUESTS_WINDOW_MS) {
        this.recentRequestsMs.delete(id); // This user stopped: keep nothing in memory.
      }
    }
    const requestsMs = this.recentRequestsMs.get(userId) ?? [];
    this.recentRequestsMs.set(
      userId,
      addRecent(requestsMs, nowMs, REQUESTS_WINDOW_MS, MAX_REQUESTS),
    );
  }

  private find(robotId: string, sessionId: string): DrivingSession | undefined {
    return [this.sessions.get(robotId), this.replacedSessions.get(robotId)].find(
      (session) => session?.sessionId === sessionId,
    );
  }

  private findOwn(robotId: string, sessionId: string, userId: string): DrivingSession {
    const session = this.find(robotId, sessionId);
    if (session === undefined) {
      throw new ManualControlRefusedError(
        `This driving session of robot ${robotId} is over. Take control again.`,
      );
    }
    if (session.driver.id !== userId) {
      throw new ManualControlRefusedError(
        `This driving session of robot ${robotId} belongs to another user.`,
      );
    }
    return session;
  }

  /**
   * Orders AND reports must go on. A restarted simulator, or a cut, can lose the robot's ENDED: the
   * browser would then keep a session alive that the robot no longer has.
   */
  private endIfSilentOrStopped(session: DrivingSession): void {
    const nowMs = this.now().getTime();
    if (this.commands.stopCount(session.robotId) !== session.stopCount) {
      this.end(session, 'emergency_stop');
    } else if (nowMs - session.lastOrderMs > MAX_SILENCE_MS) {
      this.end(session, 'no_orders');
    } else if (nowMs - session.lastReportMs > MAX_SILENCE_MS) {
      this.end(session, 'lost_by_robot');
    }
  }

  /** The first reason stays. */
  private end(session: DrivingSession, reason: SessionEnd): void {
    if (session.end !== null) {
      return;
    }
    session.end = reason;
    this.logger.log(
      { robot_id: session.robotId, session_id: session.sessionId, reason },
      'Manual driving ended',
    );
  }
}
