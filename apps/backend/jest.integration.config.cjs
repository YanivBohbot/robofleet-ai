// Integration tests against real PostgreSQL and Redis containers (Testcontainers). Needs Docker.
/** @type {import('jest').Config} */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/test'],
  testMatch: ['**/*.int-spec.ts'],
  // Pulling images on a cold cache can take a while.
  testTimeout: 180_000,
  transform: {
    '^.+\.ts$': ['ts-jest', { tsconfig: '<rootDir>/tsconfig.json' }],
  },
};
