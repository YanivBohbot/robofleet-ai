import { BadRequestException } from '@nestjs/common';
import type { ValidationError } from 'class-validator';

/** One item of problem details `errors` (openapi `Problem.errors`). */
export interface FieldError {
  /** Dotted path of the offending field, e.g. `capabilities` or `pose.x_m`. */
  field: string;
  message: string;
}

/** A path we are willing to echo back. Anything else came from an attacker-chosen key. */
const SAFE_FIELD = /^[A-Za-z0-9_.-]{1,64}$/;
const UNKNOWN_FIELD = '(unknown field)';
/** class-validator's constraint name for a property the DTO does not declare (forbidNonWhitelisted). */
const WHITELIST_CONSTRAINT = 'whitelistValidation';
const NOT_ALLOWED = 'This field is not allowed.';

/**
 * class-validator errors → `{ field, message }`, one item per violated constraint. Nested objects and
 * array items give dotted paths (`waypoints.1.name`). Values are never copied: a rejected field
 * (e.g. a password) must not be echoed back.
 *
 * Keys of an unknown field are chosen by the caller, so they are not trusted either: the message of
 * a whitelist violation is fixed (class-validator's default embeds the key), and a path that is not
 * plain `[A-Za-z0-9_.-]{1,64}` is reported as "(unknown field)".
 */
export function flattenValidationErrors(errors: ValidationError[], parent = ''): FieldError[] {
  return errors.flatMap((error) => {
    const path = parent === '' ? error.property : `${parent}.${error.property}`;
    const field = SAFE_FIELD.test(path) ? path : UNKNOWN_FIELD;
    const own = Object.entries(error.constraints ?? {}).map(([constraint, message]) => ({
      field,
      message: constraint === WHITELIST_CONSTRAINT ? NOT_ALLOWED : message,
    }));
    return [...own, ...flattenValidationErrors(error.children ?? [], path)];
  });
}

/**
 * `exceptionFactory` of the global ValidationPipe. ProblemDetailsFilter renders the body as a 400
 * problem with `detail` = message and the structured `errors`.
 */
export function validationExceptionFactory(errors: ValidationError[]): BadRequestException {
  return new BadRequestException({
    message: 'The request is invalid.',
    errors: flattenValidationErrors(errors),
  });
}
