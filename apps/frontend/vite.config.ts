import react from '@vitejs/plugin-react';
import { defineConfig } from 'vitest/config';

/**
 * Dev server on 127.0.0.1 only (never `localhost`: Windows may resolve it to IPv6 first, ADR-0013).
 * The proxy keeps every call same-origin, so the backend needs no CORS configuration:
 * - /api       -> NestJS backend (apps/backend), 127.0.0.1:3000
 * - /assistant -> AI assistant (services/fleet-agent), 127.0.0.1:8100, path kept as is
 */
export default defineConfig({
  plugins: [react()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:3000', changeOrigin: true },
      '/assistant': { target: 'http://127.0.0.1:8100', changeOrigin: true },
    },
  },
  preview: {
    host: '127.0.0.1',
    port: 4173,
    strictPort: true,
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    // Unit and component tests only; e2e/ is Playwright's (`pnpm test:e2e`).
    include: ['src/**/*.test.{ts,tsx}'],
    // The map and dashboard tests render many components in jsdom. The pre-push hook runs them
    // next to Jest and pytest, and on a loaded laptop they exceeded vitest's 5 s default.
    testTimeout: 20_000,
  },
});
