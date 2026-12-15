/**
 * Auth domain errors. The HTTP adapters map them to status codes (401); the application layer knows
 * nothing about HTTP.
 */

/** Unknown email or wrong password. One error for both, so a caller cannot tell which emails exist. */
export class InvalidCredentialsError extends Error {
  constructor() {
    super('Invalid email or password.');
    this.name = 'InvalidCredentialsError';
  }
}

/** Access token missing, malformed, forged, expired or issued for another audience. */
export class InvalidAccessTokenError extends Error {
  constructor() {
    super('Missing or invalid access token.');
    this.name = 'InvalidAccessTokenError';
  }
}

/**
 * The token is valid, but its subject is not (or no longer) a stored user: the account was deleted
 * after the token was issued. Same message as InvalidAccessTokenError, so a 401 never tells a caller
 * whether an account exists.
 */
export class UnknownUserError extends Error {
  constructor() {
    super('Missing or invalid access token.');
    this.name = 'UnknownUserError';
  }
}
