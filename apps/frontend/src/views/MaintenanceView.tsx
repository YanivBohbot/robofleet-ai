import type { FleetViewProps } from '../fleet/OverviewView';
import { formatPercent, formatTemperature, statusLabel, statusTone } from '../fleet/format';
import {
  BATTERY_CRITICAL_PERCENT,
  BATTERY_LOW_PERCENT,
  SEVERITY_LABELS,
  TEMPERATURE_CRITICAL_C,
  TEMPERATURE_WARN_C,
  batteryBand,
  byBattery,
  computeWatchlist,
} from '../fleet/health';

const BAND_LABELS = { critical: 'critical', low: 'low', ok: '', unknown: 'no data' } as const;

/**
 * Maintenance engineer view: a health watchlist sorted by severity (src/fleet/health.ts, pure and
 * unit-tested), the battery of every robot against the two thresholds, and the robots charging.
 * Everything comes from the shared live snapshot: no extra request.
 */
export function MaintenanceView({ items, newestMs, hasData, isError }: FleetViewProps) {
  const watchlist = computeWatchlist(items, newestMs);
  const byId = new Map(items.map((robot) => [robot.robot_id, robot]));
  const batteries = byBattery(items);
  const charging = items.filter((robot) => robot.charging === true);
  const clear = items.length - watchlist.length;

  if (!hasData) {
    return (
      <main className="page">
        <p className="empty">{isError ? 'No live data yet.' : 'Loading the fleet…'}</p>
      </main>
    );
  }

  return (
    <main className="page page--split">
      <div className="page__main">
        <section className="panel panel--butter" aria-labelledby="watch-title">
          <div className="panel__head">
            <h2 id="watch-title" className="panel__title">
              Health watchlist{' '}
              <span className="panel__count">
                {watchlist.length} of {items.length}
              </span>
            </h2>
            <p className="table-note">
              Worst first. {clear} {clear === 1 ? 'robot has' : 'robots have'} nothing to report.
            </p>
          </div>
          {watchlist.length === 0 ? (
            <p className="empty">No robot needs attention right now.</p>
          ) : (
            <ol className="watchlist" aria-label="Robots that need attention">
              {watchlist.map((entry) => {
                const robot = byId.get(entry.robot_id);
                return (
                  <li
                    key={entry.robot_id}
                    className={`watch watch--${entry.severity}`}
                    data-robot-id={entry.robot_id}
                  >
                    <div className="watch__head">
                      <span
                        className={`status status--${entry.severity === 'critical' ? 'critical' : 'warn'}`}
                      >
                        {SEVERITY_LABELS[entry.severity]}
                      </span>
                      <span className="watch__robot">{entry.robot_id}</span>
                      {robot !== undefined && (
                        <span className="watch__facts">
                          {statusLabel(robot.operational_status)}, battery{' '}
                          {formatPercent(robot.battery_percentage)}
                          {robot.charging === true ? ' (charging)' : ''}, temperature{' '}
                          {formatTemperature(robot.temperature_c)}
                        </span>
                      )}
                    </div>
                    <ul className="watch__reasons">
                      {entry.reasons.map((reason) => (
                        <li key={reason.text} className={`reason reason--${reason.severity}`}>
                          <span className="visually-hidden">
                            {SEVERITY_LABELS[reason.severity]}:{' '}
                          </span>
                          {reason.text}
                        </li>
                      ))}
                    </ul>
                  </li>
                );
              })}
            </ol>
          )}
        </section>
        <section className="panel panel--note" aria-labelledby="thresholds-title">
          <h2 id="thresholds-title" className="panel__title">
            How the watchlist decides
          </h2>
          <p>
            These are display thresholds for the simulated fleet, chosen to sort what to look at
            first. They are not robot limits or safety limits: those belong to the simulated safety
            controller inside the simulator.
          </p>
          <dl className="facts facts--inline">
            <div>
              <dt>Battery</dt>
              <dd>
                critical under {BATTERY_CRITICAL_PERCENT} %, low under {BATTERY_LOW_PERCENT} %. A
                charging robot counts one level lower.
              </dd>
            </div>
            <div>
              <dt>Temperature</dt>
              <dd>
                warning from {TEMPERATURE_WARN_C} °C, critical from {TEMPERATURE_CRITICAL_C} °C
              </dd>
            </div>
            <div>
              <dt>Status and data</dt>
              <dd>
                Error and E-stopped are critical. Maintenance, no live data and more than 5 s behind
                the newest robot are warnings.
              </dd>
            </div>
          </dl>
        </section>
      </div>
      <aside className="page__side" aria-label="Battery and charging">
        <section className="panel panel--sky" aria-labelledby="battery-title">
          <div className="panel__head">
            <h2 id="battery-title" className="panel__title">
              Battery, lowest first
            </h2>
          </div>
          <ul className="bars" aria-label="Battery by robot">
            {batteries.map((robot) => {
              const value = robot.battery_percentage;
              const band = batteryBand(value);
              const width = value === null ? 0 : Math.min(Math.max(value, 0), 100);
              return (
                <li key={robot.robot_id} className={`bar bar--${band}`}>
                  <span className="bar__label">{robot.robot_id}</span>
                  <span className="bar__track" aria-hidden="true">
                    <span className="bar__fill" style={{ width: `${String(width)}%` }} />
                    <span
                      className="bar__rule"
                      style={{ left: `${String(BATTERY_CRITICAL_PERCENT)}%` }}
                    />
                    <span
                      className="bar__rule"
                      style={{ left: `${String(BATTERY_LOW_PERCENT)}%` }}
                    />
                  </span>
                  <span className="bar__value num">
                    {formatPercent(value)}
                    {BAND_LABELS[band] !== '' && (
                      <span className="bar__band"> {BAND_LABELS[band]}</span>
                    )}
                    {robot.charging === true && <span className="bar__band"> charging</span>}
                  </span>
                </li>
              );
            })}
          </ul>
          <p className="bars__key">
            Ticks at {BATTERY_CRITICAL_PERCENT} % and {BATTERY_LOW_PERCENT} %.
          </p>
        </section>
        <section className="panel panel--mint" aria-labelledby="charging-title">
          <h2 id="charging-title" className="panel__title">
            Charging <span className="panel__count">{charging.length}</span>
          </h2>
          {charging.length === 0 ? (
            <p className="empty">No robot is charging.</p>
          ) : (
            <ul className="plain-list">
              {charging.map((robot) => (
                <li key={robot.robot_id}>
                  <span className="watch__robot">{robot.robot_id}</span>
                  <span className="num">{formatPercent(robot.battery_percentage, 1)}</span>
                  <span className={`status status--${statusTone(robot.operational_status)}`}>
                    {statusLabel(robot.operational_status)}
                  </span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </aside>
    </main>
  );
}
