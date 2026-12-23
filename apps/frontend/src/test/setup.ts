import { cleanup, configure } from '@testing-library/react';
import { afterEach, vi } from 'vitest';

// findBy*/waitFor give up after 1 s by default. The pre-push hook runs these tests next to Jest
// and pytest, and on a loaded laptop a login-then-logout flow took 1.5 s with no code change.
// The waits still end as soon as the element appears; only the give-up time is longer.
configure({ asyncUtilTimeout: 5_000 });

// Vitest globals are off, so Testing Library cannot register its own cleanup.
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
