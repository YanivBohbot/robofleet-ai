import { describe, expect, it } from 'vitest';

import type { Pose } from '../api/types';
import {
  DEFAULT_VIEWPORT,
  WAREHOUSE,
  clampToFloor,
  headingTip,
  isInsideFloor,
  screenToSvg,
  svgRotationDeg,
  svgToWorld,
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

describe('svgToWorld (a click on the map -> REP-103 map frame)', () => {
  it.each([
    [0, 0],
    [40, 25],
    [30, 20],
    [12.3, 4.5],
  ])('is the inverse of worldToSvg at (%d, %d), whatever the scale and padding', (x, y) => {
    for (const viewport of [VIEWPORT, DEFAULT_VIEWPORT, { ...VIEWPORT, scale: 7, padding: 0 }]) {
      const point = svgToWorld(worldToSvg(x, y, viewport), viewport);
      expect(point?.x_m).toBeCloseTo(x);
      expect(point?.y_m).toBeCloseTo(y);
    }
  });

  it('refuses a point in the margin around the floor instead of moving it to the wall', () => {
    expect(svgToWorld({ x: 2, y: 100 }, VIEWPORT)).toBeNull();
    expect(svgToWorld({ x: 100, y: 2 }, VIEWPORT)).toBeNull();
    expect(svgToWorld({ x: 406, y: 100 }, VIEWPORT)).toBeNull();
    expect(svgToWorld({ x: 100, y: 256 }, VIEWPORT)).toBeNull();
  });
});

describe('screenToSvg (a click on the page -> SVG units)', () => {
  // The viewBox of VIEWPORT is 410 x 260.
  const CENTRE = { x: 205, y: 130 };

  it('scales with the displayed size and takes the position on the page into account', () => {
    const box = { left: 100, top: 50, width: 820, height: 520 };
    expect(screenToSvg({ x: 100, y: 50 }, box, VIEWPORT)).toEqual({ x: 0, y: 0 });
    expect(screenToSvg({ x: 510, y: 310 }, box, VIEWPORT)).toEqual(CENTRE);
  });

  it('ignores the empty bands left and right when the box is wider than the drawing', () => {
    const box = { left: 0, top: 0, width: 1000, height: 260 };
    expect(screenToSvg({ x: 500, y: 130 }, box, VIEWPORT)).toEqual(CENTRE);
    expect(screenToSvg({ x: 295, y: 0 }, box, VIEWPORT)).toEqual({ x: 0, y: 0 });
  });

  it('ignores the empty bands above and below when the box is taller than the drawing', () => {
    const box = { left: 0, top: 0, width: 205, height: 330 };
    expect(screenToSvg({ x: 102.5, y: 165 }, box, VIEWPORT)).toEqual(CENTRE);
  });

  it('never gives a floor position for a map that is not displayed', () => {
    const box = { left: 0, top: 0, width: 0, height: 0 };
    expect(svgToWorld(screenToSvg({ x: 10, y: 10 }, box, VIEWPORT), VIEWPORT)).toBeNull();
  });
});
