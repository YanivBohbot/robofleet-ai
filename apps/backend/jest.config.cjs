// Unit (src/**/*.spec.ts) and e2e (test/**/*.e2e-spec.ts) tests. They need no Docker and no running
// infrastructure: `pnpm verify` runs them. Testcontainers tests live in jest.integration.config.cjs.
/** @type {import('jest').Config} */
module.exports = {
  testEnvironment: 'node',
  roots: ['<rootDir>/src', '<rootDir>/test'],
  testMatch: ['**/*.spec.ts', '**/*.e2e-spec.ts'],
  transform: {
    '^.+\.ts$': ['ts-jest', { tsconfig: '<rootDir>/tsconfig.json' }],
  },
};
