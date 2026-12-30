import { useNow } from '../fleet/useLiveSnapshot';

/** A snapshot older than this (browser clock) is shown as delayed. Polling is every 1 s. */
const DELAYED_AFTER_MS = 3000;

function formatAge(ms: number): string {
  const seconds = Math.max(0, ms) / 1000;
  return seconds < 60 ? `${seconds.toFixed(0)} s ago` : `${(seconds / 60).toFixed(0)} min ago`;
}

/** "3 s ago". It has its own clock, so that a tick renders these few words and not the page. */
export function SnapshotAge({ receivedAtMs }: { receivedAtMs: number }) {
  return formatAge(useNow(1000) - receivedAtMs);
}

interface SnapshotFeedProps {
  hasData: boolean;
  isError: boolean;
  noTelemetry: boolean;
  /** Browser time of the last successful poll. */
  receivedAtMs: number;
}

/** The state of the feed in one word, and the age of the last snapshot. */
export function SnapshotFeed({ hasData, isError, noTelemetry, receivedAtMs }: SnapshotFeedProps) {
  const ageMs = useNow(1000) - receivedAtMs;
  const feed: { tone: 'ok' | 'warn' | 'critical' | 'neutral'; label: string } = !hasData
    ? { tone: 'neutral', label: isError ? 'No data' : 'Connecting' }
    : isError
      ? { tone: 'critical', label: 'Not updating' }
      : ageMs > DELAYED_AFTER_MS
        ? { tone: 'warn', label: 'Delayed' }
        : noTelemetry
          ? { tone: 'warn', label: 'No telemetry' }
          : { tone: 'ok', label: 'Live' };
  return (
    <>
      <span className={`feed feed--${feed.tone}`}>{feed.label}</span>{' '}
      <span className="num">{hasData ? formatAge(ageMs) : '—'}</span>
    </>
  );
}
