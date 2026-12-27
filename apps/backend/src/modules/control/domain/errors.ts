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
