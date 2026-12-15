// @vitest-environment node
// Pure geometry plus a file read: node, not jsdom (jsdom gives import.meta.url an http scheme).
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';

import { DOCK_SIZE_M, WAREHOUSE } from '../fleet/mapGeometry';
import {
  BAY_WIDTH_M,
  DOCK_ZONE,
  RACK_RUNS,
  ROBOT_CLEARANCE_M,
  SCENARIO_ROBOTS,
  chargerRect,
  clearanceM,
  palletSlots,
  rackRect,
  rectRectDistance,
  rectSegmentDistance,
  rectTriangleDistance,
  robotKeepOut,
  seededRandom,
  solidFootprints,
  type Rect,
} from './warehouseLayout';

const SCENARIO = fileURLToPath(
  new URL('../../../../robotics/python-simulator/scenarios/warehouse-1.yaml', import.meta.url),
);

const unit: Rect = { xMin: 0, xMax: 1, yMin: 0, yMax: 1 };

describe('distance helpers', () => {
  it('measures rectangle to segment, 0 when crossing', () => {
    expect(
      rectSegmentDistance(unit, [
        [3, 0.5],
        [5, 0.5],
      ]),
    ).toBeCloseTo(2, 10);
    expect(
      rectSegmentDistance(unit, [
        [-1, 0.5],
        [2, 0.5],
      ]),
    ).toBe(0);
    // A rectangle corner nearest to the middle of a diagonal segment.
    expect(
      rectSegmentDistance(unit, [
        [3, 0],
        [0, 3],
      ]),
    ).toBeCloseTo(Math.SQRT2 / 2, 10);
  });

  it('measures rectangle to triangle, 0 when inside or overlapping', () => {
    const big = [
      [-10, -10],
      [10, -10],
      [0, 10],
    ] as const;
    expect(rectTriangleDistance(unit, big)).toBe(0);
    const far = [
      [5, 0],
      [6, 0],
      [5, 1],
    ] as const;
    expect(rectTriangleDistance(unit, far)).toBeCloseTo(4, 10);
  });

  it('measures rectangle to rectangle', () => {
    expect(rectRectDistance(unit, { xMin: 4, xMax: 5, yMin: 5, yMax: 6 })).toBeCloseTo(5, 10);
    expect(rectRectDistance(unit, { xMin: 0.5, xMax: 2, yMin: 0.5, yMax: 2 })).toBe(0);
  });
});

describe('scenario copy', () => {
  it('matches warehouse-1.yaml: starts, routes and docks', () => {
    const yaml = readFileSync(SCENARIO, 'utf8');
    const robots = [
      ...yaml.matchAll(
        /robot_id: (\S+)[\s\S]*?start: \{ x_m: ([\d.-]+), y_m: ([\d.-]+)[\s\S]*?route: \[([^\]]+)\][\s\S]*?dock: (\d+)/g,
      ),
    ].map((match) => ({
      id: match[1],
      start: [Number(match[2]), Number(match[3])],
      route: (match[4] ?? '').split(',').map((name) => name.trim()),
      dock: Number(match[5]),
    }));
    expect(robots).toEqual(
      SCENARIO_ROBOTS.map((robot) => ({
        ...robot,
        start: [...robot.start],
        route: [...robot.route],
      })),
    );
  });
});

describe('robot keep-out area', () => {
  const keepOut = robotKeepOut();

  it('covers every start, waypoint and dock', () => {
    for (const robot of SCENARIO_ROBOTS) {
      const [x, y] = robot.start;
      expect(clearanceM({ xMin: x, xMax: x, yMin: y, yMax: y }, keepOut)).toBe(0);
    }
    for (const [x, y] of [...Object.values(WAREHOUSE.waypoints), ...WAREHOUSE.docks]) {
      expect(clearanceM({ xMin: x, xMax: x, yMin: y, yMax: y }, keepOut)).toBe(0);
    }
  });

  it('covers a dock return from the middle of a route segment', () => {
    // Robot 3 (dock 0 at (1, 1)) low on battery halfway from D (10, 20) to E (20, 12.5).
    const [fromX, fromY] = [15, 16.25];
    const [x, y] = [(fromX + 1) / 2, (fromY + 1) / 2];
    expect(clearanceM({ xMin: x, xMax: x, yMin: y, yMax: y }, keepOut)).toBe(0);
  });

  it('leaves the east storage strip free', () => {
    expect(clearanceM({ xMin: 32, xMax: 40, yMin: 0, yMax: 25 }, keepOut)).toBeGreaterThan(1.9);
  });
});

describe('scenery placement', () => {
  const keepOut = robotKeepOut();

  it.each(solidFootprints().map((item) => [item.id, item.rect] as const))(
    '%s keeps the robot clearance and stays on the floor',
    (_id, rect) => {
      expect(clearanceM(rect, keepOut)).toBeGreaterThanOrEqual(ROBOT_CLEARANCE_M);
      expect(rect.xMin).toBeGreaterThanOrEqual(0);
      expect(rect.yMin).toBeGreaterThanOrEqual(0);
      expect(rect.xMax).toBeLessThanOrEqual(WAREHOUSE.widthM);
      expect(rect.yMax).toBeLessThanOrEqual(WAREHOUSE.heightM);
    },
  );

  it('never overlaps two solid items, except a lane line along a rack face', () => {
    const items = solidFootprints().filter(
      (item) => !item.id.startsWith('lane-') && !item.id.startsWith('light-'),
    );
    for (const [index, a] of items.entries()) {
      for (const b of items.slice(index + 1)) {
        expect(rectRectDistance(a.rect, b.rect), `${a.id} / ${b.id}`).toBeGreaterThan(0);
      }
    }
  });

  it('keeps the chargers off the dock squares and the dock band around both docks', () => {
    const half = DOCK_SIZE_M / 2;
    for (const dock of WAREHOUSE.docks) {
      const square = {
        xMin: dock[0] - half,
        xMax: dock[0] + half,
        yMin: dock[1] - half,
        yMax: dock[1] + half,
      };
      expect(rectRectDistance(chargerRect(dock), square)).toBeGreaterThan(0);
      expect(square.xMin).toBeGreaterThanOrEqual(DOCK_ZONE.xMin);
      expect(square.xMax).toBeLessThanOrEqual(DOCK_ZONE.xMax);
      expect(square.yMin).toBeGreaterThanOrEqual(DOCK_ZONE.yMin);
      expect(square.yMax).toBeLessThanOrEqual(DOCK_ZONE.yMax);
    }
    for (const [x, y] of Object.values(WAREHOUSE.waypoints)) {
      expect(rectRectDistance(DOCK_ZONE, { xMin: x, xMax: x, yMin: y, yMax: y })).toBeGreaterThan(
        1,
      );
    }
  });
});

describe('pallet slots', () => {
  it('is deterministic and stays inside its rack', () => {
    expect(palletSlots()).toEqual(palletSlots());
    const slots = palletSlots();
    expect(slots.length).toBeGreaterThan(60);
    for (const slot of slots) {
      const inside = RACK_RUNS.some((run) => {
        const rect = rackRect(run);
        return slot.x > rect.xMin && slot.x < rect.xMax && slot.y > rect.yMin && slot.y < rect.yMax;
      });
      expect(inside).toBe(true);
    }
  });

  it('puts two pallets per bay per level at most', () => {
    const capacity = RACK_RUNS.reduce((total, run) => total + run.bays * run.deep * 2 * 3, 0);
    expect(palletSlots().length).toBeLessThanOrEqual(capacity);
    expect(BAY_WIDTH_M / 2).toBeGreaterThan(1.2); // a 1.2 m pallet fits in half a bay
  });

  it('draws from a seeded random generator in [0, 1)', () => {
    const random = seededRandom(1);
    for (let i = 0; i < 100; i += 1) {
      const value = random();
      expect(value).toBeGreaterThanOrEqual(0);
      expect(value).toBeLessThan(1);
    }
  });
});

describe('the clearance check rejects bad placements', () => {
  it.each([
    ['inside the patrol loop', { xMin: 18, xMax: 20, yMin: 8, yMax: 9 }],
    [
      'on a dock return path (south-west, between the docks and A)',
      { xMin: 4, xMax: 5, yMin: 2.5, yMax: 3 },
    ],
    ['against the east edge of the loop', { xMin: 30.6, xMax: 31.4, yMin: 10, yMax: 12 }],
    ['by robot 5 start, north of C', { xMin: 26, xMax: 28, yMin: 23, yMax: 24 }],
    ['near the dock-to-D diagonal', { xMin: 4.5, xMax: 6, yMin: 13, yMax: 13.8 }],
  ])('%s', (_name, rect) => {
    expect(clearanceM(rect)).toBeLessThan(ROBOT_CLEARANCE_M);
  });
});
