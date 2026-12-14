import type { Pose } from '../api/types';

/**
 * Warehouse floor geometry, copied from the `map` section of
 * robotics/python-simulator/scenarios/warehouse-1.yaml (keep both in sync until the API serves
 * site maps). The scenario gives explicit bounds: width_m 40 and height_m 25. The map frame origin
 * (0, 0) is assumed at the south-west corner, since every start pose, dock and waypoint lies in
 * [0, 40] x [0, 25].
 */
export const WAREHOUSE = {
  widthM: 40,
  heightM: 25,
  docks: [
    [1.0, 1.0],
    [1.0, 4.0],
  ],
  waypoints: {
    A: [10.0, 5.0],
    B: [30.0, 5.0],
    C: [30.0, 20.0],
    D: [10.0, 20.0],
    E: [20.0, 12.5],
  },
} as const;

/** The patrol loop drawn as floor tape, in visiting order (closed: D connects back to A). */
export const ROUTE_LOOP = ['A', 'B', 'C', 'D'] as const;

/** Side of the square drawn for a charging dock, in metres. */
export const DOCK_SIZE_M = 1.4;

export interface MapViewport {
  /** Pixels (SVG user units) per metre. */
  scale: number;
  /** Margin around the floor, in SVG user units. */
  padding: number;
  widthM: number;
  heightM: number;
}

export const DEFAULT_VIEWPORT: MapViewport = {
  scale: 20,
  padding: 28,
  widthM: WAREHOUSE.widthM,
  heightM: WAREHOUSE.heightM,
};

export interface SvgPoint {
  x: number;
  y: number;
}

/** Size of the SVG viewBox for a viewport. */
export function viewBoxSize(viewport: MapViewport): { width: number; height: number } {
  return {
    width: viewport.widthM * viewport.scale + 2 * viewport.padding,
    height: viewport.heightM * viewport.scale + 2 * viewport.padding,
  };
}

/**
 * Map frame (REP-103: x east/right, y north/up) -> SVG (x right, y DOWN). The y axis is flipped:
 * y = 0 m is the bottom edge of the floor and y = heightM the top edge.
 */
export function worldToSvg(xM: number, yM: number, viewport: MapViewport): SvgPoint {
  return {
    x: viewport.padding + xM * viewport.scale,
    y: viewport.padding + (viewport.heightM - yM) * viewport.scale,
  };
}

export function isInsideFloor(xM: number, yM: number, viewport: MapViewport): boolean {
  return xM >= 0 && xM <= viewport.widthM && yM >= 0 && yM <= viewport.heightM;
}

/** Keeps a pose's marker on the drawing; the detail panel still shows the true coordinates. */
export function clampToFloor(xM: number, yM: number, viewport: MapViewport): [number, number] {
  return [Math.min(Math.max(xM, 0), viewport.widthM), Math.min(Math.max(yM, 0), viewport.heightM)];
}

/**
 * Tip of the heading arrow, `lengthM` metres ahead of the robot along its yaw. Computed in the map
 * frame then transformed, so the y flip applies to the heading too: yaw = +π/2 (north) points UP
 * on screen. The equivalent SVG rotation is -yaw.
 */
export function headingTip(pose: Pose, lengthM: number, viewport: MapViewport): SvgPoint {
  const [x, y] = clampToFloor(pose.x_m, pose.y_m, viewport);
  return worldToSvg(
    x + lengthM * Math.cos(pose.yaw_rad),
    y + lengthM * Math.sin(pose.yaw_rad),
    viewport,
  );
}

/** SVG `rotate()` angle in degrees for a map-frame yaw (clockwise-positive in SVG). */
export function svgRotationDeg(yawRad: number): number {
  return (-yawRad * 180) / Math.PI;
}
