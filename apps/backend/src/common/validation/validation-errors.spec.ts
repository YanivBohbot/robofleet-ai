import { BadRequestException } from '@nestjs/common';
import { ValidationError } from 'class-validator';

import { flattenValidationErrors, validationExceptionFactory } from './validation-errors';

function error(
  property: string,
  constraints?: Record<string, string>,
  children: ValidationError[] = [],
): ValidationError {
  const result = new ValidationError();
  result.property = property;
  result.children = children;
  if (constraints !== undefined) {
    result.constraints = constraints;
  }
  return result;
}

describe('flattenValidationErrors', () => {
  it('gives one { field, message } per violated constraint', () => {
    expect(
      flattenValidationErrors([
        error('serial_number', {
          matches: 'serial_number must match /^[A-Za-z0-9-]{1,40}$/',
          isString: 'serial_number must be a string',
        }),
        error('role', { whitelistValidation: 'property role should not exist' }),
      ]),
    ).toEqual([
      { field: 'serial_number', message: 'serial_number must match /^[A-Za-z0-9-]{1,40}$/' },
      { field: 'serial_number', message: 'serial_number must be a string' },
      { field: 'role', message: 'This field is not allowed.' },
    ]);
  });

  it('joins nested paths with dots (objects and array indexes)', () => {
    expect(
      flattenValidationErrors([
        error('pose', undefined, [error('x_m', { isNumber: 'x_m must be a number' })]),
        error('waypoints', undefined, [
          error('1', undefined, [error('name', { isString: 'name must be a string' })]),
        ]),
      ]),
    ).toEqual([
      { field: 'pose.x_m', message: 'x_m must be a number' },
      { field: 'waypoints.1.name', message: 'name must be a string' },
    ]);
  });
});

describe('flattenValidationErrors on attacker-chosen keys', () => {
  const unknown = (key: string) =>
    error(key, { whitelistValidation: `property ${key} should not exist` });

  it('replaces the whitelist message with a fixed one (the key is never echoed in a message)', () => {
    expect(flattenValidationErrors([unknown('role')])).toEqual([
      { field: 'role', message: 'This field is not allowed.' },
    ]);
  });

  it.each([
    ['a control character', 'a\u0000b'],
    ['markup', '<script>'],
    ['a space', 'a b'],
    ['a 65-character key', 'k'.repeat(65)],
    ['a lone surrogate', '\ud800'],
  ])('reports a key with %s as "(unknown field)"', (_case, key) => {
    expect(flattenValidationErrors([unknown(key)])).toEqual([
      { field: '(unknown field)', message: 'This field is not allowed.' },
    ]);
  });

  it('applies the same rule to a nested path', () => {
    expect(flattenValidationErrors([error('pose', undefined, [unknown('x y')])])).toEqual([
      { field: '(unknown field)', message: 'This field is not allowed.' },
    ]);
  });
});

describe('validationExceptionFactory', () => {
  it('builds a 400 whose body carries the structured errors', () => {
    const exception = validationExceptionFactory([
      error('model', { isString: 'model must be a string' }),
    ]);

    expect(exception).toBeInstanceOf(BadRequestException);
    expect(exception.getResponse()).toEqual({
      message: 'The request is invalid.',
      errors: [{ field: 'model', message: 'model must be a string' }],
    });
  });
});
