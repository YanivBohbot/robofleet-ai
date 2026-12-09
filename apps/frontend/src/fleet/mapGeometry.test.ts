import { describe, expect, it } from 'vitest';

import type { Pose } from '../api/types';
import {
  DEFAULT_VIEWPORT,
  WAREHOUSE,
  clampToFloor,
  headingTip,
  isInsideFloor,
  svgRotationDeg,
  viewBoxSize,
  worldToSvg,
  type MapViewport,
} from './mapGeometry';

const VIEWPORT: MapViewport = { scale: 10, padding: 5, widthM: 40, heightM: 25 };

function pose(x: number, y: number, yaw: number): Pose {
  return { frame_id: 'map', x_m: x, y_m: y, yaw_rad: yaw };
}

describe('worldToSvg (REP-103 map frame -> SVG)', () => {
  it('puts the map origin at the bottom-left corner of the floor', () => {
    expect(worldToSvg(0, 0, VIEWPORT)).toEqual({ x: 5, y: 5 + 250 });
  });

  it('puts (width, height) at the top-right corner', () => {
    expect(worldToSvg(40, 25, VIEWPORT)).toEqual({ x: 5 + 400, y: 5 });
  });

  it('flips y: north (larger y) is higher on screen (smaller SVG y)', () => {
    const south = worldToSvg(10, 2, VIEWPORT);
    const north = worldToSvg(10, 20, VIEWPORT);
    expect(north.y).toBeLessThan(south.y);
    expect(north.x).toBe(south.x);
  });

  it('keeps x: east (larger x) is further right', () => {
    expect(worldToSvg(30, 5, VIEWPORT).x).toBeGreaterThan(worldToSvg(10, 5, VIEWPORT).x);
  });

  it('sizes the viewBox from the floor plus padding', () => {
    expect(viewBoxSize(VIEWPORT)).toEqual({ width: 410, height: 260 });
    expect(viewBoxSize(DEFAULT_VIEWPORT)).toEqual({ width: 856, height: 556 });
  });
});

describe('floor bounds', () => {
  it('uses the warehouse-1 scenario size (40 x 25 m)', () => {
    expect(DEFAULT_VIEWPORT.widthM).toBe(40);
    expect(DEFAULT_VIEWPORT.heightM).toBe(25);
  });

  it('contains every scenario dock and waypoint', () => {
    const points = [...WAREHOUSE.docks, ...Object.values(WAREHOUSE.waypoints)];
    for (const [x, y] of points) {
      expect(isInsideFloor(x, y, DEFAULT_VIEWPORT)).toBe(true);
    }
  });

  it('detects and clamps positions outside the floor', () => {
    expect(isInsideFloor(-0.1, 3, VIEWPORT)).toBe(false);
    expect(isInsideFloor(20, 25.5, VIEWPORT)).toBe(false);
    expect(clampToFloor(-3, 30, VIEWPORT)).toEqual([0, 25]);
    expect(clampToFloor(12, 7, VIEWPORT)).toEqual([12, 7]);
  });
});

describe('heading', () => {
  const centre = worldToSvg(20, 10, VIEWPORT);

  it('yaw 0 points east (right on screen)', () => {
    const tip = headingTip(pose(20, 10, 0), 1, VIEWPORT);
    expect(tip.x).toBeCloseTo(centre.x + 10);
    expect(tip.y).toBeCloseTo(centre.y);
  });

  it('yaw +pi/2 points north (UP on screen)', () => {
    const tip = headingTip(pose(20, 10, Math.PI / 2), 1, VIEWPORT);
    expect(tip.x).toBeCloseTo(centre.x);
    expect(tip.y).toBeCloseTo(centre.y - 10);
  });

  it('yaw pi points west and yaw -pi/2 points south (down on screen)', () => {
    const west = headingTip(pose(20, 10, Math.PI), 1, VIEWPORT);
    expect(west.x).toBeCloseTo(centre.x - 10);
    const south = headingTip(pose(20, 10, -Math.PI / 2), 1, VIEWPORT);
    expect(south.y).toBeCloseTo(centre.y + 10);
  });

  it('turns a counter-clockwise yaw into a negative (counter-clockwise) SVG rotation', () => {
    expect(svgRotationDeg(Math.PI / 2)).toBeCloseTo(-90);
    expect(svgRotationDeg(-Math.PI / 2)).toBeCloseTo(90);
    expect(svgRotationDeg(0)).toBeCloseTo(0);
  });
});
