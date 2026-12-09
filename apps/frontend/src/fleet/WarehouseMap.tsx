import type { KeyboardEvent } from 'react';

import type { RobotLiveState } from '../api/types';
import { formatPercent, shortRobotId, statusLabel, statusTone } from './format';
import { isPossiblyStale, lagSeconds } from './freshness';
import {
  DEFAULT_VIEWPORT,
  WAREHOUSE,
  clampToFloor,
  headingTip,
  isInsideFloor,
  svgRotationDeg,
  viewBoxSize,
  worldToSvg,
} from './mapGeometry';

interface WarehouseMapProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
}

const VIEWPORT = DEFAULT_VIEWPORT;
const SIZE = viewBoxSize(VIEWPORT);
/** Marker radius on screen (SVG units): readable at any zoom, about 0.55 m at 20 px/m. */
const ROBOT_RADIUS = 11;
const HEADING_LENGTH_M = 1.1;
const DOCK_SIZE_M = 1.4;

const LOOP = ['A', 'B', 'C', 'D'] as const;

function GridLines() {
  const lines = [];
  for (let x = 0; x <= VIEWPORT.widthM; x += 1) {
    const a = worldToSvg(x, 0, VIEWPORT);
    const b = worldToSvg(x, VIEWPORT.heightM, VIEWPORT);
    lines.push(
      <line
        key={`x${String(x)}`}
        x1={a.x}
        y1={a.y}
        x2={b.x}
        y2={b.y}
        className={x % 5 === 0 ? 'map__grid map__grid--major' : 'map__grid'}
      />,
    );
  }
  for (let y = 0; y <= VIEWPORT.heightM; y += 1) {
    const a = worldToSvg(0, y, VIEWPORT);
    const b = worldToSvg(VIEWPORT.widthM, y, VIEWPORT);
    lines.push(
      <line
        key={`y${String(y)}`}
        x1={a.x}
        y1={a.y}
        x2={b.x}
        y2={b.y}
        className={y % 5 === 0 ? 'map__grid map__grid--major' : 'map__grid'}
      />,
    );
  }
  return <g aria-hidden="true">{lines}</g>;
}

function FloorMarkings() {
  const loop = LOOP.map((name) => {
    const [x, y] = WAREHOUSE.waypoints[name];
    const p = worldToSvg(x, y, VIEWPORT);
    return `${String(p.x)},${String(p.y)}`;
  }).join(' ');
  const scaleStart = worldToSvg(0, 0, VIEWPORT);
  const fiveMetres = 5 * VIEWPORT.scale;
  return (
    <g aria-hidden="true">
      <polygon points={loop} className="map__aisle" />
      {WAREHOUSE.docks.map(([x, y], index) => {
        const corner = worldToSvg(x - DOCK_SIZE_M / 2, y + DOCK_SIZE_M / 2, VIEWPORT);
        const side = DOCK_SIZE_M * VIEWPORT.scale;
        return (
          <g key={`dock${String(index)}`}>
            <rect
              x={corner.x}
              y={corner.y}
              width={side}
              height={side}
              className="map__dock"
              fill="url(#dock-hatch)"
            />
            <text x={corner.x + side + 4} y={corner.y + side / 2} className="map__note">
              {`Dock ${String(index + 1)}`}
            </text>
          </g>
        );
      })}
      {Object.entries(WAREHOUSE.waypoints).map(([name, [x, y]]) => {
        const p = worldToSvg(x, y, VIEWPORT);
        return (
          <g key={name} transform={`translate(${String(p.x)} ${String(p.y)})`}>
            <rect x={-4} y={-4} width={8} height={8} transform="rotate(45)" className="map__wp" />
            <text x={8} y={-8} className="map__wp-label">
              {name}
            </text>
          </g>
        );
      })}
      {/* Scale bar (5 m) and REP-103 axes at the origin, in the bottom margin. */}
      <g transform={`translate(${String(scaleStart.x)} ${String(scaleStart.y + 16)})`}>
        <line x1={0} y1={0} x2={fiveMetres} y2={0} className="map__scale" />
        <line x1={0} y1={-4} x2={0} y2={4} className="map__scale" />
        <line x1={fiveMetres} y1={-4} x2={fiveMetres} y2={4} className="map__scale" />
        <text x={fiveMetres + 6} y={4} className="map__note">
          5 m
        </text>
      </g>
      <text x={scaleStart.x - 6} y={scaleStart.y + 4} className="map__note" textAnchor="end">
        0
      </text>
      <text
        x={worldToSvg(VIEWPORT.widthM, 0, VIEWPORT).x}
        y={scaleStart.y + 20}
        className="map__note"
        textAnchor="end"
      >
        {`x east → ${String(VIEWPORT.widthM)} m`}
      </text>
      <text
        x={scaleStart.x - 6}
        y={worldToSvg(0, VIEWPORT.heightM, VIEWPORT).y + 4}
        className="map__note"
        textAnchor="end"
      >
        {String(VIEWPORT.heightM)}
      </text>
      <text
        x={scaleStart.x}
        y={worldToSvg(0, VIEWPORT.heightM, VIEWPORT).y - 10}
        className="map__note"
      >
        y north ↑ (map frame, REP-103)
      </text>
    </g>
  );
}

interface RobotMarkerProps {
  robot: RobotLiveState & { pose: NonNullable<RobotLiveState['pose']> };
  stale: boolean;
  selected: boolean;
  onSelect: (robotId: string) => void;
}

function RobotMarker({ robot, stale, selected, onSelect }: RobotMarkerProps) {
  const { pose } = robot;
  const [x, y] = clampToFloor(pose.x_m, pose.y_m, VIEWPORT);
  const centre = worldToSvg(x, y, VIEWPORT);
  const tip = headingTip(pose, HEADING_LENGTH_M, VIEWPORT);
  const tone = statusTone(robot.operational_status);
  const outside = !isInsideFloor(pose.x_m, pose.y_m, VIEWPORT);
  const label = [
    robot.robot_id,
    statusLabel(robot.operational_status),
    `battery ${formatPercent(robot.battery_percentage)}`,
    stale ? 'possibly stale' : null,
    outside ? 'outside the floor plan' : null,
  ]
    .filter((part) => part !== null)
    .join(', ');

  function onKeyDown(event: KeyboardEvent<SVGGElement>) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onSelect(robot.robot_id);
    }
  }

  const classes = ['robot', `robot--${tone}`];
  if (stale) classes.push('robot--stale');
  if (selected) classes.push('robot--selected');

  return (
    <g
      className={classes.join(' ')}
      role="button"
      tabIndex={0}
      aria-label={label}
      aria-pressed={selected}
      data-robot-id={robot.robot_id}
      onClick={() => {
        onSelect(robot.robot_id);
      }}
      onKeyDown={onKeyDown}
    >
      <title>{label}</title>
      <line x1={centre.x} y1={centre.y} x2={tip.x} y2={tip.y} className="robot__heading" />
      <polygon
        points="0,-5 9,0 0,5"
        transform={`translate(${String(tip.x)} ${String(tip.y)}) rotate(${String(svgRotationDeg(pose.yaw_rad))})`}
        className="robot__arrow"
      />
      <circle cx={centre.x} cy={centre.y} r={ROBOT_RADIUS + 5} className="robot__ring" />
      <circle cx={centre.x} cy={centre.y} r={ROBOT_RADIUS} className="robot__body" />
      <text x={centre.x} y={centre.y} dy="0.35em" className="robot__label">
        {shortRobotId(robot.robot_id)}
      </text>
    </g>
  );
}

const LEGEND = [
  { tone: 'active', label: 'Moving or on mission' },
  { tone: 'ok', label: 'Charging' },
  { tone: 'neutral', label: 'Idle or unknown' },
  { tone: 'warn', label: 'Maintenance' },
  { tone: 'critical', label: 'Error or E-stopped' },
] as const;

export function WarehouseMap({ items, newestMs, selectedId, onSelect }: WarehouseMapProps) {
  const placed = items.filter((robot): robot is RobotMarkerProps['robot'] => robot.pose !== null);
  const unplaced = items.length - placed.length;
  // Draw the selected robot last so it sits on top of any neighbour.
  const ordered = [...placed].sort(
    (a, b) => Number(a.robot_id === selectedId) - Number(b.robot_id === selectedId),
  );

  return (
    <figure className="map">
      <svg
        className="map__svg"
        viewBox={`0 0 ${String(SIZE.width)} ${String(SIZE.height)}`}
        role="group"
        aria-label={`Warehouse floor map, ${String(WAREHOUSE.widthM)} by ${String(WAREHOUSE.heightM)} metres`}
      >
        <defs>
          <pattern
            id="dock-hatch"
            width="6"
            height="6"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <line x1="0" y1="0" x2="0" y2="6" className="map__hatch" />
          </pattern>
        </defs>
        <rect
          x={VIEWPORT.padding}
          y={VIEWPORT.padding}
          width={VIEWPORT.widthM * VIEWPORT.scale}
          height={VIEWPORT.heightM * VIEWPORT.scale}
          className="map__floor"
        />
        <GridLines />
        <FloorMarkings />
        {ordered.map((robot) => (
          <RobotMarker
            key={robot.robot_id}
            robot={robot}
            stale={isPossiblyStale(lagSeconds(robot, newestMs))}
            selected={robot.robot_id === selectedId}
            onSelect={onSelect}
          />
        ))}
      </svg>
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
            Dashed: possibly stale
          </li>
        </ul>
        <p className="map__hint">
          Grid 1 m. Arrows show heading.
          {unplaced > 0 &&
            ` ${String(unplaced)} robot${unplaced === 1 ? '' : 's'} without a known position ${unplaced === 1 ? 'is' : 'are'} not drawn.`}
        </p>
      </figcaption>
    </figure>
  );
}
