import type { MissionTarget } from '../api/missions';
import { DEFAULT_VIEWPORT, WAREHOUSE, isInsideFloor } from '../floorMap/mapGeometry';

export type PointName = keyof typeof WAREHOUSE.waypoints;

/** A click this close to a named point means that point. */
export const SNAP_DISTANCE_M = 0.8;

/** The text of the x and y fields. The map and the A to E buttons only fill them in. */
export interface TargetDraft {
  x: string;
  y: string;
}

export const EMPTY_DRAFT: TargetDraft = { x: '', y: '' };

export const POINT_NAMES = Object.keys(WAREHOUSE.waypoints) as PointName[];

export function namedTarget(name: PointName): MissionTarget {
  const [x, y] = WAREHOUSE.waypoints[name];
  return { x_m: x, y_m: y };
}

export function draftOf(target: MissionTarget): TargetDraft {
  return { x: target.x_m.toFixed(1), y: target.y_m.toFixed(1) };
}

export function hasEmptyField(draft: TargetDraft): boolean {
  return draft.x.trim() === '' || draft.y.trim() === '';
}

function roundToTenth(value: number): number {
  return Math.round(value * 10) / 10;
}

/**
 * The target the fields describe, or null when they do not hold a point of the floor. Rounded to
 * 0.1 m, which is also how it is displayed: the operator confirms exactly what is sent.
 */
export function readDraft(draft: TargetDraft): MissionTarget | null {
  if (hasEmptyField(draft)) {
    return null;
  }
  const x = Number(draft.x);
  const y = Number(draft.y);
  if (!isInsideFloor(x, y, DEFAULT_VIEWPORT)) {
    return null;
  }
  return { x_m: roundToTenth(x), y_m: roundToTenth(y) };
}

/** "(30.0, 20.0)": x then y, in metres, in the map frame. */
export function formatPoint(target: MissionTarget): string {
  return `(${target.x_m.toFixed(1)}, ${target.y_m.toFixed(1)})`;
}

/** "C (30.0, 20.0)" for a named point, "(12.3, 4.0)" for any other. */
export function formatTarget(target: MissionTarget): string {
  const name = POINT_NAMES.find((candidate) => {
    const point = namedTarget(candidate);
    return point.x_m === target.x_m && point.y_m === target.y_m;
  });
  return name === undefined ? formatPoint(target) : `${name} ${formatPoint(target)}`;
}

export function snapToNamedPoint(clicked: MissionTarget): MissionTarget {
  const near = POINT_NAMES.map(namedTarget).find(
    (point) => Math.hypot(point.x_m - clicked.x_m, point.y_m - clicked.y_m) <= SNAP_DISTANCE_M,
  );
  return near ?? clicked;
}
