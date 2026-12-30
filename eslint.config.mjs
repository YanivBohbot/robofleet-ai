// Root ESLint flat config for every TypeScript workspace member.
// Type-aware rules use the TypeScript project service, so each package's tsconfig.json is picked up.
// Module boundaries of the backend (ADR-0002) are enforced with eslint-plugin-boundaries.
import eslint from '@eslint/js';
import boundaries from 'eslint-plugin-boundaries';
import { defineConfig } from 'eslint/config';
import prettier from 'eslint-config-prettier';
import tseslint from 'typescript-eslint';

const BACKEND_SRC = 'apps/backend/src';

export default defineConfig(
  {
    ignores: [
      '**/node_modules/**',
      '**/dist/**',
      '**/coverage/**',
      // Playwright output (apps/dashboard e2e), gitignored
      '**/test-results/**',
      '**/playwright-report/**',
      '**/gen/**',
      // Prisma Client, generated and gitignored (`db:generate`)
      'apps/backend/src/infrastructure/prisma/generated/**',
      '**/.venv/**',
      // Local, gitignored tool state
      '.remember/**',
      '.claude/**',
      'eslint.config.mjs',
      '**/jest.config.cjs',
      '**/jest.*.config.cjs',
    ],
  },
  eslint.configs.recommended,
  tseslint.configs.strictTypeChecked,
  {
    languageOptions: {
      parserOptions: {
        projectService: true,
        tsconfigRootDir: import.meta.dirname,
      },
    },
    rules: {
      // CLAUDE.md: no `any` without a justification comment.
      '@typescript-eslint/no-explicit-any': 'error',
    },
  },
  {
    // Plain Node scripts (scripts/demo.mjs): no tsconfig covers them, so no type-aware rules.
    files: ['scripts/**/*.mjs'],
    extends: [tseslint.configs.disableTypeChecked],
    languageOptions: {
      globals: {
        AbortSignal: 'readonly',
        URL: 'readonly',
        console: 'readonly',
        fetch: 'readonly',
        process: 'readonly',
        setTimeout: 'readonly',
      },
    },
  },
  {
    // NestJS modules are empty classes that carry a @Module() decorator.
    files: ['apps/backend/**/*.ts'],
    rules: {
      '@typescript-eslint/no-extraneous-class': ['error', { allowWithDecorator: true }],
    },
  },
  {
    // Backend layering (ADR-0002). A feature module (src/modules/<name>) may use the shared kernel
    // (common), the typed config and the infrastructure adapters, but never another feature module:
    // cross-module calls will go through an explicit public API when the first one is needed.
    files: [`${BACKEND_SRC}/**/*.ts`],
    plugins: { boundaries },
    settings: {
      // The plugin delegates resolution; the bundled Node resolver needs the .ts extension.
      'import/resolver': { node: { extensions: ['.ts', '.js'] } },
      'boundaries/legacy-templates': false,
      'boundaries/elements': [
        { type: 'config', pattern: `${BACKEND_SRC}/config` },
        { type: 'common', pattern: `${BACKEND_SRC}/common` },
        { type: 'infrastructure', pattern: `${BACKEND_SRC}/infrastructure/*`, capture: ['name'] },
        { type: 'module', pattern: `${BACKEND_SRC}/modules/*`, capture: ['name'] },
        // Composition root: main.ts, app.module.ts, bootstrap.ts. Listed last so the folders above win.
        { type: 'app', pattern: BACKEND_SRC },
      ],
    },
    rules: {
      ...boundaries.configs.recommended.rules,
      // Every file under src/ must belong to a known layer.
      'boundaries/no-unknown-files': 'error',
      // SQL built from strings is an injection risk, and raw SQL also bypasses the per-module model
      // rule below. Use the typed client, or the tagged-template $queryRaw / $executeRaw.
      'no-restricted-properties': [
        'error',
        ...['$queryRawUnsafe', '$executeRawUnsafe'].map((property) => ({
          property,
          message: `${property} is forbidden: use the typed Prisma client or the tagged-template $queryRaw / $executeRaw.`,
        })),
      ],
      'boundaries/dependencies': [
        'error',
        {
          default: 'disallow',
          policies: [
            {
              from: { element: { type: 'app' } },
              allow: {
                to: { element: { types: ['app', 'config', 'common', 'infrastructure', 'module'] } },
              },
            },
            {
              from: { element: { type: 'module' } },
              allow: { to: { element: { types: ['config', 'common', 'infrastructure'] } } },
            },
            {
              from: { element: { type: 'module' } },
              allow: {
                to: {
                  element: {
                    type: 'module',
                    captured: { name: '{{ from.element.captured.name }}' },
                  },
                },
              },
            },
            {
              from: { element: { type: 'infrastructure' } },
              allow: { to: { element: { types: ['config', 'common'] } } },
            },
            {
              from: { element: { type: 'common' } },
              allow: { to: { element: { types: ['common', 'config'] } } },
            },
            {
              from: { element: { type: 'config' } },
              allow: { to: { element: { type: 'config' } } },
            },
          ],
        },
      ],
    },
  },
  // Single writer per PostgreSQL schema (ADR-0007): the Prisma Client is shared, but a module uses
  // only the models of its own schema. auth owns `identity` (User), fleet owns `fleet` (Robot),
  // control owns `control` (RobotCommand), mission owns `mission` (Mission).
  // Catches `prisma.<model>` and `this.prisma.<model>`; the narrowed client types of the
  // repositories (FleetPrisma, ControlPrisma, MissionPrisma) are the second line. Per-schema database users come in Phase 5.
  ...[
    { module: 'auth', foreign: ['robot', 'robotCommand', 'mission'] },
    { module: 'fleet', foreign: ['user', 'robotCommand', 'mission'] },
    { module: 'control', foreign: ['user', 'robot', 'mission'] },
    { module: 'mission', foreign: ['user', 'robot', 'robotCommand'] },
  ].map(({ module, foreign }) => {
    const names = foreign.map((name) => `^${name}$`).join('|');
    const message = `The ${module} module may not use another module's Prisma models (single writer per schema, ADR-0007).`;
    return {
      files: [`${BACKEND_SRC}/modules/${module}/**/*.ts`],
      rules: {
        'no-restricted-syntax': [
          'error',
          { selector: `MemberExpression[object.name='prisma'][property.name=/${names}/]`, message },
          {
            selector: `MemberExpression[object.property.name='prisma'][property.name=/${names}/]`,
            message,
          },
        ],
      },
    };
  }),
  // Must stay last: turns off stylistic rules that Prettier owns.
  prettier,
);
