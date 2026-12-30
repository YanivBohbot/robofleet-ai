import { useMemo } from 'react';

import type { RobotLiveState } from '../api/types';
import { Icon, type IconName } from '../ui/icons';
import { SEVERITY_LABELS, computeWatchlist, type ReasonKind } from '../fleet/health';

/** How many robots the card lists; the Maintenance view has the full watchlist. */
export const ALERTS_SHOWN = 4;

const KIND_ICON: Record<ReasonKind, IconName> = {
  status: 'status',
  connectivity: 'signal',
  data: 'clock',
  battery: 'battery-low',
  temperature: 'thermometer',
};

interface AlertsCardProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  hasData: boolean;
  /** Opens the Maintenance view; absent when the role does not have it. */
  onOpenMaintenance?: (() => void) | undefined;
}

/**
 * The robots that need a look, worst first: the top of the maintenance watchlist
 * (computeWatchlist), with each robot's worst reason in words. The rules are display thresholds,
 * computed in the browser, not robot or safety limits. Robot ids are rendered as text.
 */
export function AlertsCard({ items, newestMs, hasData, onOpenMaintenance }: AlertsCardProps) {
  const watchlist = useMemo(() => computeWatchlist(items, newestMs), [items, newestMs]);
  const shown = watchlist.slice(0, ALERTS_SHOWN);
  const hiddenCount = watchlist.length - shown.length;

  return (
    <section className="card alerts" aria-labelledby="alerts-title">
      <div className="panel__head">
        <h2 id="alerts-title" className="panel__title">
          Important alerts
          {watchlist.length > 0 && <span className="panel__count">{watchlist.length}</span>}
        </h2>
        {onOpenMaintenance !== undefined && (
          <button
            type="button"
            className="link-button"
            // Starts with the visible text (WCAG 2.5.3, label in name).
            aria-label="Details in the Maintenance view"
            onClick={onOpenMaintenance}
          >
            Details
          </button>
        )}
      </div>

      {!hasData ? (
        <p className="empty">Waiting for the first snapshot…</p>
      ) : items.length === 0 ? (
        <p className="empty">No robots are registered yet.</p>
      ) : watchlist.length === 0 ? (
        <p className="alerts__clear">
          <span className="alerts__clear-icon">
            <Icon name="check" />
          </span>
          <span>
            <strong>All robots operating normally</strong>
            <span className="alerts__clear-note">No robot crosses a display threshold.</span>
          </span>
        </p>
      ) : (
        <ul className="alerts__list">
          {shown.map((entry) => {
            const [first, ...others] = entry.reasons;
            if (first === undefined) {
              return null;
            }
            return (
              <li key={entry.robot_id} className={`alert-item alert-item--${entry.severity}`}>
                <span className="alert-item__icon">
                  <Icon name={KIND_ICON[first.kind]} />
                </span>
                <span className="alert-item__text">
                  <span className="alert-item__robot">{entry.robot_id}</span>
                  <span className="alert-item__message">{first.text}</span>
                  {others.length > 0 && (
                    <span className="alert-item__more">
                      and {others.length} more {others.length === 1 ? 'reason' : 'reasons'}
                    </span>
                  )}
                </span>
                <span className={`alert-dot alert-dot--${entry.severity}`}>
                  <Icon name={entry.severity === 'critical' ? 'cross' : 'bang'} />
                  <span className="visually-hidden">{SEVERITY_LABELS[entry.severity]}</span>
                </span>
              </li>
            );
          })}
        </ul>
      )}
      {hiddenCount > 0 && (
        <p className="alerts__more">
          {hiddenCount} more {hiddenCount === 1 ? 'robot' : 'robots'} on the watchlist.
        </p>
      )}
      <p className="card__note">
        Display thresholds for the simulated fleet, checked in your browser. Not safety limits.
      </p>
    </section>
  );
}
