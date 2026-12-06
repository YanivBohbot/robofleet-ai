// Root ESLint flat config for every TypeScript workspace member.
// Type-aware rules use the TypeScript project service, so each package's tsconfig.json is picked up.
// Module-boundary rules (eslint-plugin-boundaries, ADR-0002) are added with apps/backend.
import eslint from '@eslint/js';
import { defineConfig } from 'eslint/config';
import prettier from 'eslint-config-prettier';
import tseslint from 'typescript-eslint';

export default defineConfig(
  {
    ignores: [
      '**/node_modules/**',
      '**/dist/**',
      '**/coverage/**',
      '**/gen/**',
      '**/.venv/**',
      // Local, gitignored tool state
      '.remember/**',
      '.claude/**',
      'eslint.config.mjs',
      '**/jest.config.cjs',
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
  // Must stay last: turns off stylistic rules that Prettier owns.
  prettier,
);
