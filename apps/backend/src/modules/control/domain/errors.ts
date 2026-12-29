/**
 * Control domain errors. The HTTP adapter maps them to problem details; the application layer knows
 * nothing about HTTP.
 */

/** The robot is not in the fleet registry (HTTP 404). */
export class UnknownRobotError extends Error {
  constructor(readonly robotId: string) {
    super(`Robot ${robotId} is not registered.`);
    this.name = 'UnknownRobotError';
  }
}

/** The database does not answer, so the command was not sent (HTTP 503). */
export class CommandNotSentError extends Error {
  constructor(options?: ErrorOptions) {
    super('The database did not answer, so the command was not sent to the robot.', options);
    this.name = 'CommandNotSentError';
  }
}

/** The robot, or who drives it, does not allow the request (HTTP 409). */
export class ManualControlRefusedError extends Error {
  override name = 'ManualControlRefusedError';
}

/** Nothing was sent: the robot is not connected, or the database does not answer (HTTP 503). */
export class RobotUnavailableError extends Error {
  override name = 'RobotUnavailableError';
}

/** The command was sent, but the robot did not confirm in time (HTTP 504). */
export class RobotNotConfirmedError extends Error {
  override name = 'RobotNotConfirmedError';
}

/** More orders, or more takes and releases, than any driver needs (HTTP 429). */
export class TooManyRequestsError extends Error {
  override name = 'TooManyRequestsError';
}
