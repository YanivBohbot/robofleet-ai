import { memo, useId, type MouseEvent } from 'react';

import type { Mission, MissionTarget } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import type { DrivingReportStore } from '../control/drivingReport';
import { isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { MapLegend } from './MapLegend';
import {
  DEFAULT_VIEWPORT,
  DOCK_SIZE_M,
  ROUTE_LOOP,
  WAREHOUSE,
  screenToSvg,
  svgToWorld,
  viewBoxSize,
  worldToSvg,
} from './mapGeometry';
import { MapTargets } from './MapTargets';
import { RobotMarker } from './RobotMarker';

export interface WarehouseMapProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  /** Where the selected robot is while someone drives it: fresher than `items`. */
  drivenReport?: DrivingReportStore | undefined;
  /** Active missions, drawn as a target and a line from the robot. */
  missions?: readonly Mission[];
  /** Present in choose mode only: a click on the floor then gives a point instead of a robot. */
  onChoosePoint?: ((point: MissionTarget) => void) | undefined;
  /** The point chosen so far, not sent yet. */
  chosenTarget?: MissionTarget | null;
}

const VIEWPORT = DEFAULT_VIEWPORT;
const SIZE = viewBoxSize(VIEWPORT);

/** About 70 lines that never change. */
const GridLines = memo(function GridLines() {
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
});

const FloorMarkings = memo(function FloorMarkings({ hatchId }: { hatchId: string }) {
  const loop = ROUTE_LOOP.map((name) => {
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
              fill={`url(#${hatchId})`}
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
            <rect x={-5} y={-5} width={10} height={10} transform="rotate(45)" className="map__wp" />
            <text x={15} y={-13} className="map__wp-label">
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
});

export function WarehouseMap({
  items,
  newestMs,
  selectedId,
  onSelect,
  drivenReport,
  missions = [],
  onChoosePoint,
  chosenTarget = null,
}: WarehouseMapProps) {
  const unplaced = items.filter((robot) => robot.pose === null).length;
  // Unique per map: two maps can be in the document (Overview kept mounted, Operations).
  const hatchId = `dock-hatch-${useId().replace(/[^A-Za-z0-9_-]/g, '')}`;
  // Draw the selected robot last so it sits on top of any neighbour.
  const ordered = [...items].sort(
    (a, b) => Number(a.robot_id === selectedId) - Number(b.robot_id === selectedId),
  );

  function choosePoint(event: MouseEvent<SVGRectElement>) {
    const svg = event.currentTarget.ownerSVGElement;
    if (svg === null) {
      return;
    }
    const click = { x: event.clientX, y: event.clientY };
    const point = svgToWorld(screenToSvg(click, svg.getBoundingClientRect(), VIEWPORT), VIEWPORT);
    if (point !== null) {
      onChoosePoint?.(point);
    }
  }

  const floor = {
    x: VIEWPORT.padding,
    y: VIEWPORT.padding,
    width: VIEWPORT.widthM * VIEWPORT.scale,
    height: VIEWPORT.heightM * VIEWPORT.scale,
  };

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
            id={hatchId}
            width="6"
            height="6"
            patternUnits="userSpaceOnUse"
            patternTransform="rotate(45)"
          >
            <line x1="0" y1="0" x2="0" y2="6" className="map__hatch" />
          </pattern>
        </defs>
        <rect {...floor} className="map__floor" />
        <GridLines />
        <FloorMarkings hatchId={hatchId} />
        <MapTargets
          robots={items}
          drivenReport={drivenReport}
          missions={missions}
          selectedId={selectedId}
          chosenTarget={chosenTarget}
        />
        {ordered.map((robot) => (
          <RobotMarker
            key={robot.robot_id}
            robot={robot}
            drivenReport={robot.robot_id === selectedId ? drivenReport : undefined}
            stale={isPossiblyStale(lagSeconds(robot, newestMs))}
            selected={robot.robot_id === selectedId}
            onSelect={onSelect}
          />
        ))}
        {/* On top of the robots, so that a click on one of them is a point of the floor too. */}
        {onChoosePoint !== undefined && (
          <rect
            {...floor}
            className="map__choose"
            data-testid="choose-point"
            onClick={choosePoint}
          />
        )}
      </svg>
      <MapLegend
        staleLabel="Dashed: possibly stale"
        hint="Grid 1 m. Arrows show heading."
        unplaced={unplaced}
      />
    </figure>
  );
}
