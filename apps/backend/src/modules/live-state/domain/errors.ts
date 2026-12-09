/**
 * Live-state domain errors. The HTTP adapter maps them to problem details; the application layer
 * knows nothing about HTTP.
 */

/** The robot is not in the fleet registry (HTTP 404, like GET /robots/{robot_id}). */
export class RobotNotRegisteredError extends Error {
  constructor(readonly robotId: string) {
    super(`Robot ${robotId} is not registered.`);
    this.name = 'RobotNotRegisteredError';
  }
}

/**
 * The live-state store (Redis) could not be read: unreachable, timed out, or it answered with an
 * error. HTTP 503. Carries no driver detail: the reader logs the error class server-side.
 */
export class LiveStateUnavailableError extends Error {
  constructor() {
    super('The live-state store is unavailable.');
    this.name = 'LiveStateUnavailableError';
  }
}

/**
 * More robots match than one snapshot may hold (LiveStateService's cap). The snapshot is never
 * silently truncated: this ends in a 500 and an error log, which signals that the endpoint needs
 * pagination before the fleet grows past the cap.
 */
export class LiveSnapshotTooLargeError extends Error {
  constructor(readonly limit: number) {
    super(`More than ${String(limit)} robots match: the live snapshot would be truncated.`);
    this.name = 'LiveSnapshotTooLargeError';
  }
}
