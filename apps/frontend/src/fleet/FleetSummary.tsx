import type { ReactNode } from 'react';

import { AmrIllustration } from '../ui/AmrIllustration';
import { Icon, type IconName } from '../ui/icons';
import { LOW_BATTERY_PERCENT, NO_VALUE, shortRobotId } from './format';
import { formatSigned, sessionDelta, type FleetSample, type SessionHistory } from './history';
import type { FleetKpis } from './kpis';

/**
 * A change since login, shown only when there is one: the baseline is the first snapshot of the
 * session and the value is the newest one. Never estimated, never a placeholder.
 */
function Delta({ value, unit = '' }: { value: number | null; unit?: string }) {
  if (value === null) {
    return null;
  }
  return (
    <span className="delta" title="Change since you logged in">
      {formatSigned(value)}
      {unit} since login
    </span>
  );
}

interface StatProps {
  label: string;
  icon: IconName;
  children: ReactNode;
}

function HeroStat({ label, icon, children }: StatProps) {
  return (
    <div className="kpi hero-stat">
      <dt className="hero-stat__label">
        <span className="hero-stat__icon">
          <Icon name={icon} />
        </span>
        {label}
      </dt>
      <dd className="hero-stat__value">{children}</dd>
    </div>
  );
}

type Tint = 'lavender' | 'mint' | 'butter' | 'sky';

interface TileProps extends StatProps {
  tint: Tint;
  alert?: boolean;
  /** Change since login, or null to show no badge. */
  change?: number | null;
}

/**
 * A tinted tile. The icon square sits inside the dt and the badge inside the dd (a dl only allows
 * dt and dd in its groups); CSS places them in the corners and puts the number above the label.
 */
function Tile({ label, icon, tint, alert = false, change = null, children }: TileProps) {
  return (
    <div className={`kpi tile tile--${tint}${alert ? ' kpi--alert' : ''}`}>
      <dt className="tile__label">
        <span className="tile__icon">
          <Icon name={icon} />
        </span>
        {label}
      </dt>
      <dd className="tile__value">
        {children}
        {change !== null && (
          <span className="tile__badge">
            <Delta value={change} />
          </span>
        )}
      </dd>
    </div>
  );
}

function Count({ count, total }: { count: number; total: number }) {
  return (
    <>
      <span className="kpi__number num">{count}</span>
      <span className="kpi__of num">of {total}</span>
    </>
  );
}

interface FleetSummaryProps {
  kpis: FleetKpis | null;
  history: SessionHistory;
  onSelect: (robotId: string) => void;
}

/**
 * The overview's headline: a hero card with three fleet numbers next to an illustration, and four
 * tinted tiles. Everything is computed from the polled snapshot (computeFleetKpis); the deltas come
 * from the session history. It re-renders every second, so it has no live region: the numbers are
 * read on demand, not announced.
 */
export function FleetSummary({ kpis, history, onSelect }: FleetSummaryProps) {
  const latest: FleetSample | null = history.samples.at(-1) ?? null;
  const delta = (key: Parameters<typeof sessionDelta>[2]) =>
    sessionDelta(history.baseline, latest, key);

  return (
    <section className="summary" aria-label="Fleet summary">
      <div className="hero">
        <div className="hero__body">
          <div className="hero__head">
            <h2 className="hero__title">Fleet overview</h2>
            <p className="hero__lead">
              warehouse-1, simulated robots. Numbers come from the live snapshot, read every second.
            </p>
          </div>
          {kpis === null ? (
            <p className="hero__waiting">Waiting for the first snapshot…</p>
          ) : (
            <dl className="hero__stats">
              <HeroStat label="Online" icon="signal">
                <Count count={kpis.online} total={kpis.total} />
                <Delta value={delta('online')} />
              </HeroStat>
              <HeroStat label="Average battery" icon="battery">
                <span className="kpi__number num">
                  {kpis.averageBattery === null ? NO_VALUE : kpis.averageBattery.toFixed(0)}
                </span>
                {kpis.averageBattery !== null && <span className="kpi__unit">%</span>}
                <span className="kpi__note num">
                  {kpis.batteryReported} of {kpis.total} reporting
                </span>
                <Delta value={delta('averageBattery')} unit=" pts" />
              </HeroStat>
              <HeroStat label="Moving" icon="route">
                <Count count={kpis.moving} total={kpis.total} />
                <Delta value={delta('moving')} />
              </HeroStat>
            </dl>
          )}
        </div>
        <AmrIllustration className="hero__art" />
      </div>

      {kpis !== null && (
        <dl className="tiles">
          <Tile label="Charging" icon="bolt" tint="mint" change={delta('charging')}>
            <Count count={kpis.charging} total={kpis.total} />
          </Tile>
          <Tile
            label="In error or E-stopped"
            icon="alert"
            tint="lavender"
            alert={kpis.inError > 0}
            change={delta('inError')}
          >
            <Count count={kpis.inError} total={kpis.total} />
          </Tile>
          <Tile
            label="Possibly stale"
            icon="clock"
            tint="butter"
            alert={kpis.possiblyStale > 0}
            change={delta('possiblyStale')}
          >
            <Count count={kpis.possiblyStale} total={kpis.total} />
            {kpis.noData > 0 && <span className="kpi__note">{kpis.noData} with no data</span>}
          </Tile>
          <LowestBatteryTile kpis={kpis} onSelect={onSelect} />
        </dl>
      )}
    </section>
  );
}

function LowestBatteryTile({
  kpis,
  onSelect,
}: {
  kpis: FleetKpis;
  onSelect: (robotId: string) => void;
}) {
  const { lowestBattery } = kpis;
  const low = lowestBattery !== null && lowestBattery.percent < LOW_BATTERY_PERCENT;
  return (
    <Tile label="Lowest battery" icon="battery-low" tint="sky" alert={low}>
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
          {low && <span className="kpi__note">under {LOW_BATTERY_PERCENT} %</span>}
        </>
      )}
    </Tile>
  );
}
