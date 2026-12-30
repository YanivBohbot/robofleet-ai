import { useQuery } from '@tanstack/react-query';
import { useEffect, useState } from 'react';

import { parseLiveSnapshot } from '../api/types';
import { useAuthedRequest } from '../auth/AuthContext';

export const LIVE_SNAPSHOT_KEY = ['robots', 'live'] as const;

/** Poll period. The telemetry is 2 Hz and heartbeats 1 Hz, so 1 s keeps the UI at <= 1 update/s. */
export const LIVE_POLL_MS = 1000;

/**
 * GET /api/v1/robots/live every second (thin Phase 3: REST polling, not the WebSocket gateway of
 * ADR-0010). TanStack Query defaults do the rest:
 * - `refetchIntervalInBackground` stays false: no polling while the tab is hidden.
 * - The key never changes, so a failed refetch keeps the last good snapshot in `data` (the error
 *   banner is shown over it).
 * - `retry: false`: the next poll is the retry. Default retries (3, with backoff) would delay the
 *   503 banner and repeat 401s.
 */
export function useLiveSnapshot() {
  const request = useAuthedRequest();
  return useQuery({
    queryKey: LIVE_SNAPSHOT_KEY,
    queryFn: async ({ signal }) =>
      parseLiveSnapshot(await request('/api/v1/robots/live', { signal })),
    refetchInterval: LIVE_POLL_MS,
    retry: false,
  });
}

/** Wall-clock "now" that ticks, for "updated N s ago" (browser clock vs browser clock only). */
export function useNow(periodMs: number): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = window.setInterval(() => {
      setNow(Date.now());
    }, periodMs);
    return () => {
      window.clearInterval(id);
    };
  }, [periodMs]);
  return now;
}
