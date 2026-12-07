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
  // Must stay last: turns off stylistic rules that Prettier owns.
  prettier,
);
