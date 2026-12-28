/**
 * Mission domain errors. The HTTP adapter maps them to problem details; the application layer knows
 * nothing about HTTP. Every message is written for the operator.
 */

/** No such robot or mission (HTTP 404). */
export class NotFoundError extends Error {
  override name = 'NotFoundError';
}

/** The robot or the mission is not in a state that allows the request (HTTP 409). */
export class MissionRefusedError extends Error {
  override name = 'MissionRefusedError';
}

/** Another mission of this robot is active (HTTP 409). Raised by the store: two requests may race. */
export class RobotBusyError extends MissionRefusedError {
  override name = 'RobotBusyError';
  constructor(robotId: string) {
    super(`Robot ${robotId} is already on a mission.`);
  }
}

/** The robot is not connected, or a store does not answer (HTTP 503). */
export class MissionUnavailableError extends Error {
  override name = 'MissionUnavailableError';
}

/** The command was sent, but the robot did not confirm in time (HTTP 504). */
export class NotConfirmedError extends Error {
  override name = 'NotConfirmedError';
}
