import { defineConfig, devices } from '@playwright/test';

/**
 * MVP smoke test against the RUNNING stack (infra, backend, telemetry worker, simulator). Not part
 * of `pnpm test` or CI. Run with E2E_EMAIL and E2E_PASSWORD set (README).
 */
export default defineConfig({
  testDir: './e2e',
  // Login is rate-limited (5 per minute per IP): never retry blindly.
  retries: 0,
  workers: 1,
  reporter: 'list',
  use: {
    baseURL: 'http://127.0.0.1:5173',
    // No traces or videos: they would record the typed password.
    trace: 'off',
    video: 'off',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
  webServer: {
    command: 'pnpm exec vite',
    url: 'http://127.0.0.1:5173',
    reuseExistingServer: true,
    timeout: 60_000,
  },
});
