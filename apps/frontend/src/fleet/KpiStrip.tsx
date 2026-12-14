import { LOW_BATTERY_PERCENT, NO_VALUE, shortRobotId, type Tone } from './format';
import type { FleetKpis } from './kpis';

/** One pip per robot while the fleet is small enough to count at a glance. */
const MAX_PIPS = 12;

function Pips({ count, total, tone }: { count: number; total: number; tone: Tone }) {
  if (total === 0 || total > MAX_PIPS) {
    return null;
  }
  return (
    <span className={`pips pips--${tone}`} aria-hidden="true">
      {Array.from({ length: total }, (_, index) => (
        <span key={index} className={index < count ? 'pip is-on' : 'pip'} />
      ))}
    </span>
  );
}

interface CountProps {
  label: string;
  count: number;
  total: number;
  tone: Tone;
  /** Highlight the cell when the count is not zero (errors, staleness). */
  alertWhenAny?: boolean;
  note?: string;
}

function CountKpi({ label, count, total, tone, alertWhenAny = false, note }: CountProps) {
  const alerting = alertWhenAny && count > 0;
  return (
    <div className={`kpi${alerting ? ` kpi--alert kpi--${tone}` : ''}`}>
      <dt className="kpi__label">{label}</dt>
      <dd className="kpi__value">
        <span className="kpi__number num">{count}</span>
        <span className="kpi__of num">of {total}</span>
        <Pips count={count} total={total} tone={tone} />
        {note !== undefined && <span className="kpi__note">{note}</span>}
      </dd>
    </div>
  );
}

interface KpiStripProps {
  kpis: FleetKpis | null;
  onSelect: (robotId: string) => void;
}

/**
 * Fleet summary computed from the polled snapshot. It re-renders every second, so it has no
 * live region: the numbers are read on demand, not announced.
 */
export function KpiStrip({ kpis, onSelect }: KpiStripProps) {
  if (kpis === null) {
    return (
      <section className="kpis kpis--empty" aria-label="Fleet summary">
        <p className="empty">Waiting for the first snapshot…</p>
      </section>
    );
  }
  const { total, lowestBattery, averageBattery } = kpis;
  const lowIsLow = lowestBattery !== null && lowestBattery.percent < LOW_BATTERY_PERCENT;
  return (
    <section className="kpis" aria-label="Fleet summary">
      <dl className="kpis__list">
        <CountKpi label="Online" count={kpis.online} total={total} tone="ok" />
        <CountKpi label="Moving" count={kpis.moving} total={total} tone="active" />
        <CountKpi label="Charging" count={kpis.charging} total={total} tone="ok" />
        <CountKpi
          label="In error or E-stopped"
          count={kpis.inError}
          total={total}
          tone="critical"
          alertWhenAny
        />
        <div className="kpi">
          <dt className="kpi__label">Average battery</dt>
          <dd className="kpi__value">
            <span className="kpi__number num">
              {averageBattery === null ? NO_VALUE : averageBattery.toFixed(0)}
            </span>
            {averageBattery !== null && <span className="kpi__unit">%</span>}
            <span className="kpi__note num">
              {kpis.batteryReported} of {total} reporting
            </span>
          </dd>
        </div>
        <div className={`kpi${lowIsLow ? ' kpi--alert kpi--warn' : ''}`}>
          <dt className="kpi__label">Lowest battery</dt>
          <dd className="kpi__value">
            {lowestBattery === null ? (
              <span className="kpi__number">{NO_VALUE}</span>
            ) : (
              <>
                <span className="kpi__number num">{lowestBattery.percent.toFixed(0)}</span>
                <span className="kpi__unit">%</span>
                <button
                  type="button"
                  className="kpi__robot"
                  title={`Select ${lowestBattery.robotId}`}
                  // Starts with the visible text (WCAG 2.5.3, label in name).
                  aria-label={`Robot ${shortRobotId(lowestBattery.robotId)}: select ${lowestBattery.robotId}`}
                  onClick={() => {
                    onSelect(lowestBattery.robotId);
                  }}
                >
                  Robot {shortRobotId(lowestBattery.robotId)}
                </button>
              </>
            )}
          </dd>
        </div>
        <CountKpi
          label="Possibly stale"
          count={kpis.possiblyStale}
          total={total}
          tone="warn"
          alertWhenAny
          {...(kpis.noData > 0 ? { note: `${String(kpis.noData)} with no data` } : {})}
        />
      </dl>
    </section>
  );
}
