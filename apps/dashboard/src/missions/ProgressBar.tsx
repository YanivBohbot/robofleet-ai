import { formatPercent } from '../fleet/format';

/** A mission's progress: the number is the information, the bar only illustrates it. */
export function ProgressBar({ percent }: { percent: number }) {
  const clamped = Math.min(Math.max(percent, 0), 100);
  return (
    <span className="progress">
      <span className="progress__track" aria-hidden="true">
        <span className="progress__fill" style={{ width: `${String(clamped)}%` }} />
      </span>
      <span className="num">{formatPercent(percent)}</span>
    </span>
  );
}
