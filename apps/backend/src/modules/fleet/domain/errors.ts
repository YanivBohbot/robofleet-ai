import type { RegistrationField } from './robot';

/**
 * Fleet domain errors. The HTTP adapter maps them to problem details (404, 409); the application
 * layer knows nothing about HTTP.
 */

export class RobotNotFoundError extends Error {
  constructor(readonly robotId: string) {
    super(`Robot ${robotId} is not registered.`);
    this.name = 'RobotNotFoundError';
  }
}

/** The robot_id is already registered with other attributes. Names the fields, never their values. */
export class RobotConflictError extends Error {
  constructor(
    readonly robotId: string,
    readonly fields: readonly RegistrationField[],
  ) {
    super(
      `Robot ${robotId} is already registered with different attributes: ${fields.join(', ')}.`,
    );
    this.name = 'RobotConflictError';
  }
}

/**
 * Raised by a RobotRepository when an insert hits an existing robot (same robot_id or serial), e.g.
 * two concurrent registrations of a new serial. The register use case re-reads and compares.
 */
export class RobotAlreadyExistsError extends Error {
  constructor(readonly robotId: string) {
    super(`Robot ${robotId} already exists.`);
    this.name = 'RobotAlreadyExistsError';
  }
}
