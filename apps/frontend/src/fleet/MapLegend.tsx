/** Status colours of the floor views (2D and 3D), always with a text label. */
const LEGEND = [
  { tone: 'active', label: 'Moving or on mission' },
  { tone: 'ok', label: 'Charging' },
  { tone: 'neutral', label: 'Idle or unknown' },
  { tone: 'warn', label: 'Maintenance' },
  { tone: 'critical', label: 'Error or E-stopped' },
] as const;

interface MapLegendProps {
  /** How the view marks a possibly stale robot, e.g. "Dashed: possibly stale". */
  staleLabel: string;
  /** One line about reading the view (grid, heading, controls). */
  hint: string;
  /** Robots without a known pose, which the view does not draw. */
  unplaced: number;
}

export function MapLegend({ staleLabel, hint, unplaced }: MapLegendProps) {
  return (
    <figcaption className="map__legend">
      <ul className="legend">
        {LEGEND.map((entry) => (
          <li key={entry.tone} className="legend__item">
            <span className={`legend__swatch legend__swatch--${entry.tone}`} aria-hidden="true" />
            {entry.label}
          </li>
        ))}
        <li className="legend__item">
          <span className="legend__swatch legend__swatch--stale" aria-hidden="true" />
          {staleLabel}
        </li>
      </ul>
      <p className="map__hint">
        {hint}
        {unplaced > 0 &&
          ` ${String(unplaced)} robot${unplaced === 1 ? '' : 's'} without a known position ${unplaced === 1 ? 'is' : 'are'} not drawn.`}
      </p>
    </figcaption>
  );
}
