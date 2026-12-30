import { useId, useMemo, useState, type PointerEvent } from 'react';

import {
  areaPath,
  monotonePath,
  nearestIndex,
  splitAtGaps,
  toPoint,
  valueDomain,
  valueTicks,
  type Frame,
  type TimedValue,
} from './chartGeometry';
import { HISTORY_GAP_MS, samplesInRange, type FleetSample } from './history';

const RANGES: readonly { ms: number; label: string }[] = [
  { ms: 60_000, label: '1 min' },
  { ms: 5 * 60_000, label: '5 min' },
  { ms: 10 * 60_000, label: '10 min' },
];

/** viewBox of the plot; the SVG is stretched to its box and strokes do not scale. */
const W = 600;
const H = 200;

function agoLabel(ms: number): string {
  const s = Math.round(ms / 1000);
  if (s <= 0) {
    return 'now';
  }
  return s < 60 ? `${String(s)} s ago` : `${(s / 60).toFixed(s % 60 === 0 ? 0 : 1)} min ago`;
}

interface BatteryChartProps {
  samples: readonly FleetSample[];
}

/**
 * Fleet average battery over the session: one sample per successful poll, kept in memory for at
 * most 10 minutes (src/overview/history.ts). One series, so no legend. Holes in the data (a hidden
 * tab, failed polls) are drawn as holes. Plain SVG; nothing animates, so reduced motion needs no
 * special case.
 */
export function BatteryChart({ samples }: BatteryChartProps) {
  const [rangeMs, setRangeMs] = useState(RANGES[0]?.ms ?? 60_000);
  const [hover, setHover] = useState<number | null>(null);
  const gradientId = `${useId().replace(/:/g, '')}-area`;

  const series: TimedValue[] = useMemo(
    () =>
      samplesInRange(samples, rangeMs).flatMap((entry) =>
        entry.averageBattery === null ? [] : [{ t: entry.t, v: entry.averageBattery }],
      ),
    [samples, rangeMs],
  );
  const last = series.at(-1);
  const values = series.map((entry) => entry.v);
  const domain = valueDomain(values);
  const frame: Frame | null =
    last === undefined ? null : { width: W, height: H, t0: last.t - rangeMs, t1: last.t, domain };
  const runs = splitAtGaps(series, HISTORY_GAP_MS);
  const low = values.length > 0 ? Math.min(...values) : null;
  const high = values.length > 0 ? Math.max(...values) : null;
  const hovered = hover === null ? undefined : series[Math.min(hover, series.length - 1)];
  const hoveredPoint = hovered !== undefined && frame !== null ? toPoint(hovered, frame) : null;
  const rangeLabel = RANGES.find((range) => range.ms === rangeMs)?.label ?? '';

  function onPointerMove(event: PointerEvent<HTMLDivElement>) {
    if (frame === null) {
      return;
    }
    const box = event.currentTarget.getBoundingClientRect();
    const fraction = box.width === 0 ? 1 : (event.clientX - box.left) / box.width;
    const index = nearestIndex(series, frame.t0 + fraction * (frame.t1 - frame.t0));
    setHover(index < 0 ? null : index);
  }

  return (
    <section className="card chart-card" aria-labelledby="chart-title">
      <div className="panel__head">
        <h2 id="chart-title" className="panel__title">
          Average battery
        </h2>
        <div className="pills pills--small" role="group" aria-label="Chart range">
          {RANGES.map((range) => (
            <button
              key={range.ms}
              type="button"
              className="pill"
              aria-pressed={range.ms === rangeMs}
              onClick={() => {
                setRangeMs(range.ms);
                setHover(null);
              }}
            >
              {range.label}
            </button>
          ))}
        </div>
      </div>
      <p className="chart__caption">
        Fleet average since you logged in, one point per poll. Kept in this tab only.
      </p>

      {last === undefined || series.length < 2 || frame === null ? (
        <p className="chart__empty">Collecting data. The line starts after two polls.</p>
      ) : (
        <>
          <p className="chart__now">
            <span className="chart__value num">{last.v.toFixed(1)}</span>
            <span className="chart__unit">% now</span>
            {low !== null && high !== null && (
              <span className="chart__range num">
                Last {rangeLabel}: low {low.toFixed(1)} %, high {high.toFixed(1)} %
              </span>
            )}
          </p>
          <div className="chart" aria-hidden="true">
            <div className="chart__y">
              {valueTicks(domain).map((tick) => (
                <span
                  key={tick}
                  className="chart__tick num"
                  style={{
                    top: `${String(100 - ((tick - domain.min) / (domain.max - domain.min || 1)) * 100)}%`,
                  }}
                >
                  {tick.toFixed(0)} %
                </span>
              ))}
            </div>
            <div
              className="chart__plot"
              onPointerMove={onPointerMove}
              onPointerLeave={() => {
                setHover(null);
              }}
            >
              <svg viewBox={`0 0 ${String(W)} ${String(H)}`} preserveAspectRatio="none">
                <defs>
                  <linearGradient id={gradientId} x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0" className="chart__area-top" />
                    <stop offset="1" className="chart__area-bottom" />
                  </linearGradient>
                </defs>
                {valueTicks(domain).map((tick) => {
                  const y = toPoint({ t: frame.t0, v: tick }, frame).y;
                  return (
                    <line
                      key={tick}
                      className="chart__grid"
                      x1={0}
                      x2={W}
                      y1={y}
                      y2={y}
                      vectorEffect="non-scaling-stroke"
                    />
                  );
                })}
                {runs.map((run) => {
                  const points = run.map((entry) => toPoint(entry, frame));
                  return (
                    <g key={run[0]?.t ?? 0}>
                      <path d={areaPath(points, H)} fill={`url(#${gradientId})`} />
                      <path
                        className="chart__line"
                        d={monotonePath(points)}
                        vectorEffect="non-scaling-stroke"
                      />
                    </g>
                  );
                })}
                {hoveredPoint !== null && (
                  <line
                    className="chart__cursor"
                    x1={hoveredPoint.x}
                    x2={hoveredPoint.x}
                    y1={0}
                    y2={H}
                    vectorEffect="non-scaling-stroke"
                  />
                )}
              </svg>
              {hoveredPoint !== null && hovered !== undefined && (
                <>
                  <span
                    className="chart__dot"
                    style={{
                      left: `${String((hoveredPoint.x / W) * 100)}%`,
                      top: `${String((hoveredPoint.y / H) * 100)}%`,
                    }}
                  />
                  <span
                    className={`chart__tip${hoveredPoint.x > W * 0.7 ? ' chart__tip--left' : ''}`}
                    style={{ left: `${String((hoveredPoint.x / W) * 100)}%` }}
                  >
                    <strong className="num">{hovered.v.toFixed(1)} %</strong>{' '}
                    {agoLabel(last.t - hovered.t)}
                  </span>
                </>
              )}
            </div>
            <div className="chart__x">
              <span>{rangeLabel} ago</span>
              <span>now</span>
            </div>
          </div>
        </>
      )}
    </section>
  );
}
