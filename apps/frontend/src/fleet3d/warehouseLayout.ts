/**
 * Decorative warehouse scenery for the 3D floor view: pallet racking, shelving, props, floor
 * markings, walls and loading doors. Pure data and geometry in the MAP frame (REP-103, metres;
 * x east, y north, origin at the south-west corner). No three.js import, so it is unit-tested.
 *
 * The scenery is DECORATION. The simulator has no obstacles: robots do not see or avoid any of
 * this. So every solid item is placed where no robot can drive, with a clearance:
 *
 * - The robots drive (almost) straight between consecutive targets: start -> route[0] -> ... in a
 *   loop. A heading controller (max 1.2 m/s, 1.5 rad/s) turns on the way, so a corner bulges out
 *   by up to v/ω = 0.8 m.
 * - With a low battery a robot leaves its route from ANY point and drives straight to its dock,
 *   then back to a waypoint of its route. The area it can cover is the union of the triangles
 *   (dock, P, Q) over every segment P-Q it can drive, which this module computes exactly.
 * - The keep-out area is that union plus the docks and the waypoints. Solid items keep
 *   ROBOT_CLEARANCE_M from it: the drawn robot's half-diagonal (about 0.87 m, robots are drawn
 *   about 1.3x real size) plus the 0.8 m turn bulge, rounded up.
 *
 * The robots, their routes and docks are copied from
 * robotics/python-simulator/scenarios/warehouse-1.yaml (a test checks the copy against the file).
 */

import { DOCK_SIZE_M, WAREHOUSE } from '../fleet/mapGeometry';

export type Point = readonly [number, number];
type WaypointName = keyof typeof WAREHOUSE.waypoints;

/** Axis-aligned rectangle on the floor, map frame. */
export interface Rect {
  xMin: number;
  xMax: number;
  yMin: number;
  yMax: number;
}

export interface ScenarioRobot {
  id: string;
  start: Point;
  route: readonly WaypointName[];
  /** Index into WAREHOUSE.docks. */
  dock: number;
}

/** Copy of the scenario's `robots` (start, route, dock). Keep in sync with the YAML. */
export const SCENARIO_ROBOTS: readonly ScenarioRobot[] = [
  { id: 'rbt-sim-amr-0001', start: [2, 2], route: ['A', 'B', 'C', 'D'], dock: 0 },
  { id: 'rbt-sim-amr-0002', start: [2, 5], route: ['E', 'C', 'A'], dock: 1 },
  { id: 'rbt-sim-amr-0003', start: [5, 10], route: ['D', 'E', 'B'], dock: 0 },
  { id: 'rbt-sim-amr-0004', start: [15, 2], route: ['B', 'C', 'E'], dock: 1 },
  { id: 'rbt-sim-amr-0005', start: [25, 22], route: ['C', 'D', 'A', 'B'], dock: 0 },
];

/** Distance every solid item keeps from anywhere a robot can be. */
export const ROBOT_CLEARANCE_M = 1.5;

// --- Keep-out area ----------------------------------------------------------------------------

export interface KeepOut {
  segments: (readonly [Point, Point])[];
  triangles: (readonly [Point, Point, Point])[];
  rects: Rect[];
}

function waypoint(name: WaypointName): Point {
  return WAREHOUSE.waypoints[name];
}

/** Where robots can drive, from the scenario: paths, dock returns, docks and waypoints. */
export function robotKeepOut(robots: readonly ScenarioRobot[] = SCENARIO_ROBOTS): KeepOut {
  const keepOut: KeepOut = { segments: [], triangles: [], rects: [] };
  for (const robot of robots) {
    const dock = WAREHOUSE.docks[robot.dock];
    if (dock === undefined) {
      throw new RangeError(`${robot.id}: no dock ${String(robot.dock)}`);
    }
    const stops = robot.route.map(waypoint);
    const first = stops[0];
    if (first === undefined) {
      throw new RangeError(`${robot.id}: empty route`);
    }
    const drives: (readonly [Point, Point])[] = [[robot.start, first]];
    stops.forEach((stop, index) => {
      drives.push([stop, stops[(index + 1) % stops.length] ?? first]);
    });
    for (const [from, to] of drives) {
      keepOut.segments.push([from, to]);
      // Low battery anywhere on this drive: straight to the dock.
      keepOut.triangles.push([dock, from, to]);
    }
    // After charging: back to any waypoint of the route.
    for (const stop of stops) {
      keepOut.segments.push([dock, stop]);
    }
  }
  const half = DOCK_SIZE_M / 2;
  for (const [x, y] of WAREHOUSE.docks) {
    keepOut.rects.push({ xMin: x - half, xMax: x + half, yMin: y - half, yMax: y + half });
  }
  for (const point of Object.values(WAREHOUSE.waypoints)) {
    keepOut.segments.push([point, point]);
  }
  return keepOut;
}

function pointSegmentDistance([px, py]: Point, [[ax, ay], [bx, by]]: readonly [Point, Point]) {
  const dx = bx - ax;
  const dy = by - ay;
  const lengthSq = dx * dx + dy * dy;
  const t =
    lengthSq === 0 ? 0 : Math.min(1, Math.max(0, ((px - ax) * dx + (py - ay) * dy) / lengthSq));
  return Math.hypot(px - (ax + t * dx), py - (ay + t * dy));
}

function cross(o: Point, a: Point, b: Point): number {
  return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0]);
}

function segmentsIntersect(p: Point, q: Point, r: Point, s: Point): boolean {
  const d1 = cross(r, s, p);
  const d2 = cross(r, s, q);
  const d3 = cross(p, q, r);
  const d4 = cross(p, q, s);
  return ((d1 > 0 && d2 < 0) || (d1 < 0 && d2 > 0)) && ((d3 > 0 && d4 < 0) || (d3 < 0 && d4 > 0));
}

function insideRect([x, y]: Point, rect: Rect): boolean {
  return x >= rect.xMin && x <= rect.xMax && y >= rect.yMin && y <= rect.yMax;
}

function corners(rect: Rect): Point[] {
  return [
    [rect.xMin, rect.yMin],
    [rect.xMax, rect.yMin],
    [rect.xMax, rect.yMax],
    [rect.xMin, rect.yMax],
  ];
}

function edges(points: readonly Point[]): (readonly [Point, Point])[] {
  return points.map((point, index) => [point, points[(index + 1) % points.length] ?? point]);
}

/** Shortest distance between a rectangle and a segment (0 if they touch). */
export function rectSegmentDistance(rect: Rect, segment: readonly [Point, Point]): number {
  if (insideRect(segment[0], rect) || insideRect(segment[1], rect)) {
    return 0;
  }
  const rectEdges = edges(corners(rect));
  if (rectEdges.some(([a, b]) => segmentsIntersect(a, b, segment[0], segment[1]))) {
    return 0;
  }
  return Math.min(
    ...segment.map((point) =>
      Math.min(...rectEdges.map((edge) => pointSegmentDistance(point, edge))),
    ),
    ...corners(rect).map((corner) => pointSegmentDistance(corner, segment)),
  );
}

function insideTriangle(point: Point, [a, b, c]: readonly [Point, Point, Point]): boolean {
  const d1 = cross(a, b, point);
  const d2 = cross(b, c, point);
  const d3 = cross(c, a, point);
  const negative = d1 < 0 || d2 < 0 || d3 < 0;
  const positive = d1 > 0 || d2 > 0 || d3 > 0;
  return !(negative && positive);
}

/** Shortest distance between a rectangle and a filled triangle (0 if they overlap). */
export function rectTriangleDistance(rect: Rect, triangle: readonly [Point, Point, Point]): number {
  if (corners(rect).some((corner) => insideTriangle(corner, triangle))) {
    return 0;
  }
  return Math.min(...edges(triangle).map((edge) => rectSegmentDistance(rect, edge)));
}

/** Shortest distance between two rectangles (0 if they overlap). */
export function rectRectDistance(a: Rect, b: Rect): number {
  const dx = Math.max(0, a.xMin - b.xMax, b.xMin - a.xMax);
  const dy = Math.max(0, a.yMin - b.yMax, b.yMin - a.yMax);
  return Math.hypot(dx, dy);
}

/** Distance from a footprint to the nearest place a robot can be. */
export function clearanceM(rect: Rect, keepOut: KeepOut = robotKeepOut()): number {
  return Math.min(
    ...keepOut.segments.map((segment) => rectSegmentDistance(rect, segment)),
    ...keepOut.triangles.map((triangle) => rectTriangleDistance(rect, triangle)),
    ...keepOut.rects.map((other) => rectRectDistance(rect, other)),
  );
}

// --- Layout -----------------------------------------------------------------------------------

/** Pallet racking: one bay holds two pallets side by side per level. */
export const BAY_WIDTH_M = 2.7;
export const RACK_DEPTH_M = 1.1;
/** Beam heights; level 0 is the floor. */
export const RACK_LEVELS_M = [0, 1.4, 2.8] as const;
export const RACK_HEIGHT_M = 4.0;

/** A straight run of racking: `bays` bays from (x, y) along +x or +y, one or two deep. */
export interface RackRun {
  id: string;
  x: number;
  y: number;
  along: 'x' | 'y';
  bays: number;
  /** 2 = two rows back to back. */
  deep: 1 | 2;
}

export const RACK_RUNS: readonly RackRun[] = [
  // East storage: a back-to-back run by the travel area, a 3.4 m aisle, a run along the wall.
  { id: 'east-double-south', x: 31.8, y: 1.0, along: 'y', bays: 3, deep: 2 },
  { id: 'east-double-north', x: 31.8, y: 14.2, along: 'y', bays: 3, deep: 2 },
  { id: 'east-wall-south', x: 37.4, y: 1.0, along: 'y', bays: 3, deep: 1 },
  { id: 'east-wall-north', x: 37.4, y: 14.2, along: 'y', bays: 3, deep: 1 },
  // North wall, east of the loading doors.
  { id: 'north-wall', x: 14.6, y: 23.6, along: 'x', bays: 3, deep: 1 },
];

export function rackRect(run: RackRun): Rect {
  const length = run.bays * BAY_WIDTH_M;
  const depth = run.deep * RACK_DEPTH_M;
  return run.along === 'y'
    ? { xMin: run.x, xMax: run.x + depth, yMin: run.y, yMax: run.y + length }
    : { xMin: run.x, xMax: run.x + length, yMin: run.y, yMax: run.y + depth };
}

/** Light shelving units (the "Shelf Tall" model): 2.06 m wide, 0.81 m deep, 3.1 m high. */
export const SHELF_SIZE_M = { width: 2.06, depth: 0.81, height: 3.1 } as const;

/** Shelving in the west, stepped back from the diagonal the robots drive from the docks to D. */
export const SHELF_UNITS: readonly { id: string; x: number; y: number }[] = [
  // (x, y) = south-west corner; units run along +x, backs to the south.
  { id: 'west-row1-1', x: 0.4, y: 9.0 },
  { id: 'west-row2-1', x: 0.4, y: 13.0 },
  { id: 'west-row2-2', x: 2.5, y: 13.0 },
  { id: 'west-row3-1', x: 0.4, y: 17.0 },
  { id: 'west-row3-2', x: 2.5, y: 17.0 },
  { id: 'west-row3-3', x: 4.6, y: 17.0 },
];

export function shelfRect(unit: { x: number; y: number }): Rect {
  return {
    xMin: unit.x,
    xMax: unit.x + SHELF_SIZE_M.width,
    yMin: unit.y,
    yMax: unit.y + SHELF_SIZE_M.depth,
  };
}

/** Loading doors in the north wall (x range), with a hatched loading zone in front. */
export const DOORS: readonly { id: string; xMin: number; xMax: number }[] = [
  { id: 'door-1', xMin: 2.5, xMax: 6.5 },
  { id: 'door-2', xMin: 8.5, xMax: 12.5 },
];
export const DOOR_HEIGHT_M = 4.0;
export const LOADING_ZONE_DEPTH_M = 2.6;

export function loadingZoneRect(door: { xMin: number; xMax: number }): Rect {
  return {
    xMin: door.xMin,
    xMax: door.xMax,
    yMin: WAREHOUSE.heightM - LOADING_ZONE_DEPTH_M,
    yMax: WAREHOUSE.heightM,
  };
}

export const WALL_HEIGHT_M = 5.0;
/** South and west walls are low, so they never hide a robot from the default camera. */
export const LOW_WALL_HEIGHT_M = 0.5;
export const WALL_THICKNESS_M = 0.3;

/** Floor props: stacked pallets and carton stacks, placed in free corners. */
export interface Prop {
  id: string;
  kind: 'pallet-stack' | 'cartons' | 'cone';
  x: number;
  y: number;
  /** Footprint half-sizes, for the clearance check. */
  halfX: number;
  halfY: number;
  /** Rotation about up, radians (map frame, counter-clockwise). */
  yawRad: number;
  /** Pallets in a stack. */
  count?: number;
}

export const PROPS: readonly Prop[] = [
  {
    id: 'pallets-doors',
    kind: 'pallet-stack',
    x: 7.5,
    y: 24.1,
    halfX: 0.6,
    halfY: 0.5,
    yawRad: 0,
    count: 6,
  },
  {
    id: 'pallets-north',
    kind: 'pallet-stack',
    x: 1.1,
    y: 23.9,
    halfX: 0.6,
    halfY: 0.5,
    yawRad: 0.1,
    count: 4,
  },
  { id: 'cartons-doors', kind: 'cartons', x: 13.6, y: 24.0, halfX: 0.5, halfY: 0.4, yawRad: 0.3 },
  { id: 'cartons-west', kind: 'cartons', x: 0.9, y: 20.5, halfX: 0.5, halfY: 0.4, yawRad: -0.4 },
  { id: 'cartons-east', kind: 'cartons', x: 39.3, y: 12.6, halfX: 0.5, halfY: 0.4, yawRad: 1.2 },
  { id: 'cone-door-1-w', kind: 'cone', x: 2.2, y: 22.2, halfX: 0.25, halfY: 0.25, yawRad: 0 },
  { id: 'cone-door-1-e', kind: 'cone', x: 6.8, y: 22.2, halfX: 0.25, halfY: 0.25, yawRad: 0 },
  { id: 'cone-door-2-w', kind: 'cone', x: 8.2, y: 22.2, halfX: 0.25, halfY: 0.25, yawRad: 0 },
  { id: 'cone-door-2-e', kind: 'cone', x: 12.8, y: 22.2, halfX: 0.25, halfY: 0.25, yawRad: 0 },
];

export function propRect(prop: Prop): Rect {
  return {
    xMin: prop.x - prop.halfX,
    xMax: prop.x + prop.halfX,
    yMin: prop.y - prop.halfY,
    yMax: prop.y + prop.halfY,
  };
}

/** Pendant lights, hung from the roof trusses over the storage areas only (never over the
 * robots' area). Ceiling height for the trusses and the lamp hooks. */
export const CEILING_HEIGHT_M = 5.0;
export const LIGHTS: readonly Point[] = [
  [35.8, 4.0],
  [35.8, 9.0],
  [35.8, 16.5],
  [35.8, 21.5],
  [16.0, 24.3],
  [20.0, 24.3],
];

/** Solid yellow lane lines (start and end points), along the storage aisles. */
export const LANE_WIDTH_M = 0.1;
export const LANES: readonly (readonly [Point, Point])[] = [
  // East aisle, both sides.
  [
    [34.25, 0.6],
    [34.25, 24.4],
  ],
  [
    [37.15, 0.6],
    [37.15, 24.4],
  ],
  // Edge of the east storage, facing the travel area.
  [
    [31.6, 0.6],
    [31.6, 24.4],
  ],
  // In front of the north racks.
  [
    [14.4, 23.35],
    [23.0, 23.35],
  ],
];

/** Lane line as a thin rectangle (axis-aligned lines only). */
export function laneRect([[ax, ay], [bx, by]]: readonly [Point, Point]): Rect {
  const half = LANE_WIDTH_M / 2;
  return {
    xMin: Math.min(ax, bx) - half,
    xMax: Math.max(ax, bx) + half,
    yMin: Math.min(ay, by) - half,
    yMax: Math.max(ay, by) + half,
  };
}

/** Hatched band around the charging docks, and the chargers on the west wall. */
export const DOCK_ZONE: Rect = { xMin: 0, xMax: 2.4, yMin: 0, yMax: 5.4 };
export const DOCK_ZONE_BAND_M = 0.3;
export const CHARGER_DEPTH_M = 0.12;
export const CHARGER_WIDTH_M = 0.7;
export const CHARGER_HEIGHT_M = 1.0;

export function chargerRect([, y]: Point): Rect {
  return {
    xMin: 0,
    xMax: CHARGER_DEPTH_M,
    yMin: y - CHARGER_WIDTH_M / 2,
    yMax: y + CHARGER_WIDTH_M / 2,
  };
}

/** Every item that must keep ROBOT_CLEARANCE_M from the robots (the chargers and the dock
 * band are the exceptions: robots dock to them on purpose). */
export function solidFootprints(): { id: string; rect: Rect }[] {
  return [
    ...RACK_RUNS.map((run) => ({ id: run.id, rect: rackRect(run) })),
    ...SHELF_UNITS.map((unit) => ({ id: unit.id, rect: shelfRect(unit) })),
    ...PROPS.map((prop) => ({ id: prop.id, rect: propRect(prop) })),
    ...LANES.map((lane, index) => ({ id: `lane-${String(index)}`, rect: laneRect(lane) })),
    ...DOORS.map((door) => ({ id: `${door.id}-zone`, rect: loadingZoneRect(door) })),
    ...LIGHTS.map(([x, y], index) => ({
      id: `light-${String(index)}`,
      rect: { xMin: x - 0.25, xMax: x + 0.25, yMin: y - 0.25, yMax: y + 0.25 },
    })),
  ];
}

// --- Pallet loads -----------------------------------------------------------------------------

/** Small deterministic PRNG (mulberry32), so the racks look the same on every load. */
export function seededRandom(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (state + 0x6d2b79f5) >>> 0;
    let t = state;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

/** One pallet position in a rack: centre on the floor plan, height of its level. */
export interface PalletSlot {
  x: number;
  y: number;
  levelM: number;
  /** Rack direction, so the pallet's long side runs along the beams. */
  along: 'x' | 'y';
  /** Height of the load on the pallet (0 = empty pallet), metres. */
  loadM: number;
}

/** Pallet positions of every rack run, about 80 % loaded, with varied load heights. */
export function palletSlots(runs: readonly RackRun[] = RACK_RUNS, seed = 7): PalletSlot[] {
  const random = seededRandom(seed);
  const slots: PalletSlot[] = [];
  for (const run of runs) {
    for (let row = 0; row < run.deep; row += 1) {
      const across = (row + 0.5) * RACK_DEPTH_M;
      for (let bay = 0; bay < run.bays; bay += 1) {
        for (const side of [0.25, 0.75]) {
          const along = (bay + side) * BAY_WIDTH_M;
          for (const levelM of RACK_LEVELS_M) {
            if (random() < 0.18) {
              continue;
            }
            const top = levelM === RACK_LEVELS_M[RACK_LEVELS_M.length - 1];
            const loadM = random() < 0.1 ? 0 : (top ? 0.6 : 0.75) + random() * 0.45;
            slots.push({
              x: run.along === 'y' ? run.x + across : run.x + along,
              y: run.along === 'y' ? run.y + along : run.y + across,
              levelM,
              along: run.along,
              loadM,
            });
          }
        }
      }
    }
  }
  return slots;
}
