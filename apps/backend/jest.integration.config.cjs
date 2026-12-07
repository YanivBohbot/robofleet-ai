// Integration tests against real PostgreSQL and Redis containers (Testcontainers). Needs Docker.
/** @type {import('jest').Config} */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/test'],
  testMatch: ['**/*.int-spec.ts'],
  // Pulling images on a cold cache can take a while.
  testTimeout: 180_000,
  // Same as jest.config.cjs: the suite drives the Prisma repository adapter from src, and the
  // generated client imports `./x.js` while only `x.ts` exists on disk.
  moduleNameMapper: { '^(\\.{1,2}/.*)\\.js$': '$1' },
  transform: {
    '^.+\.ts$': ['ts-jest', { tsconfig: '<rootDir>/tsconfig.json' }],
  },
};
