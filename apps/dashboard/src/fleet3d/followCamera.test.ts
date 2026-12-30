import { PerspectiveCamera, Vector3 } from 'three';
import { describe, expect, it } from 'vitest';

import { WAREHOUSE } from '../floorMap/mapGeometry';
import { stepFollow, viewBehind, viewFromAbove, type FollowState } from './followCamera';
import {
  CAMERA_FOV_DEG,
  mapToScene,
  sceneToMap,
  shortestAngleDelta,
  type CameraFraming,
  type PlanarPose,
} from './sceneGeometry';
import { CEILING_HEIGHT_M, RACK_RUNS, SHELF_UNITS, rackRect, shelfRect } from './warehouseLayout';

const at = (xM: number, yM: number, yawRad = 0): PlanarPose => ({ xM, yM, yawRad });
const settledView = (robot: PlanarPose) => viewBehind(robot, stepFollow(null, robot, 0));

/** Where a point of the map is on the screen: x to the right, y up, both in [-1, 1] inside it. */
function onScreen(view: CameraFraming, xM: number, yM: number): Vector3 {
  const camera = new PerspectiveCamera(CAMERA_FOV_DEG, 856 / 556, 0.5, 600);
  camera.position.set(...view.position);
  camera.lookAt(...view.target);
  camera.updateMatrixWorld();
  return new Vector3(...mapToScene(xM, yM)).project(camera);
}

/** A point `ahead` and `left` metres from the robot, as the robot sees it. */
function near(robot: PlanarPose, ahead: number, left: number): [number, number] {
  const cos = Math.cos(robot.yawRad);
  const sin = Math.sin(robot.yawRad);
  return [robot.xM + ahead * cos - left * sin, robot.yM + ahead * sin + left * cos];
}

/** Every 2.5 m of the floor, walls included, and every 15 degrees. */
const EVERYWHERE: PlanarPose[] = [];
for (let x = 0; x <= WAREHOUSE.widthM; x += 2.5) {
  for (let y = 0; y <= WAREHOUSE.heightM; y += 2.5) {
    for (let turn = 0; turn < 24; turn += 1) {
      EVERYWHERE.push(at(x, y, (turn * Math.PI) / 12));
    }
  }
}

describe('behind the robot', () => {
  it.each([0, 1, Math.PI / 2, Math.PI, -2])(
    'has forward up and left on the left at yaw %f',
    (yaw) => {
      const robot = at(20, 12.5, yaw);
      const view = settledView(robot);
      const middle = onScreen(view, robot.xM, robot.yM);
      const ahead = onScreen(view, ...near(robot, 3, 0));
      const left = onScreen(view, ...near(robot, 0, 1));
      expect(middle.x).toBeCloseTo(0);
      expect(ahead.x).toBeCloseTo(0);
      expect(ahead.y).toBeGreaterThan(middle.y + 0.3);
      expect(left.x).toBeLessThan(-0.1);
    },
  );

  it('is 7 m behind and 3.6 m high with room around', () => {
    const { xM, yM, zM } = sceneToMap(settledView(at(20, 12.5)).position);
    expect([xM, yM, zM]).toEqual([13, 12.5, 3.6]);
  });

  it('stays inside the building with the robot in the picture and forward up, wherever it is', () => {
    for (const robot of EVERYWHERE) {
      const view = settledView(robot);
      const where = JSON.stringify(robot);
      const camera = sceneToMap(view.position);
      expect(camera.xM, where).toBeGreaterThanOrEqual(0);
      expect(camera.xM, where).toBeLessThanOrEqual(WAREHOUSE.widthM);
      expect(camera.yM, where).toBeGreaterThanOrEqual(0);
      expect(camera.yM, where).toBeLessThanOrEqual(WAREHOUSE.heightM);
      expect(camera.zM, where).toBeLessThan(CEILING_HEIGHT_M);
      // The whole robot, 1.3 m long.
      for (const ahead of [-0.65, 0.65]) {
        const point = onScreen(view, ...near(robot, ahead, 0));
        expect(Math.abs(point.x), where).toBeLessThan(0.9);
        expect(Math.abs(point.y), where).toBeLessThan(1);
      }
      const ahead = onScreen(view, ...near(robot, 1.5, 0)).sub(onScreen(view, robot.xM, robot.yM));
      expect(ahead.y, where).toBeGreaterThan(0);
      expect(Math.abs(ahead.x), where).toBeLessThan(ahead.y);
    }
  });

  it('has no rack between it and the robot, unless the robot is inside one', () => {
    const tall = [...RACK_RUNS.map(rackRect), ...SHELF_UNITS.map(shelfRect)];
    const isInside = (x: number, y: number) =>
      tall.some((r) => x >= r.xMin && x <= r.xMax && y >= r.yMin && y <= r.yMax);
    const outside = EVERYWHERE.filter((robot) => !isInside(robot.xM, robot.yM));
    for (const robot of outside) {
      const camera = sceneToMap(settledView(robot).position);
      for (let share = 0; share <= 1; share += 0.05) {
        const x = robot.xM + share * (camera.xM - robot.xM);
        const y = robot.yM + share * (camera.yM - robot.yM);
        expect(isInside(x, y), JSON.stringify(robot)).toBe(false);
      }
    }
    // A robot that leaves the east racks: the camera is close to it, and higher.
    const close = sceneToMap(settledView(at(30.5, 5, Math.PI)).position);
    expect(close.xM).toBeLessThan(31.8);
    expect(close.zM).toBeGreaterThan(3.8);
  });
});

describe('from one frame to the next', () => {
  const run = (from: FollowState, robot: PlanarPose, frames: number, dtS: number) => {
    let state = from;
    for (let frame = 0; frame < frames; frame += 1) {
      state = stepFollow(state, robot, dtS);
    }
    return state;
  };

  it('turns smoothly, by the shortest way, then settles exactly', () => {
    const start = stepFollow(null, at(20, 12.5, 3), 0);
    const target = at(20, 12.5, -3);
    const first = stepFollow(start, target, 1 / 60);
    expect(shortestAngleDelta(3, first.yawRad)).toBeGreaterThan(0);
    expect(shortestAngleDelta(3, first.yawRad)).toBeLessThan(0.1);
    expect(first.settled).toBe(false);
    const last = run(start, target, 90, 1 / 60);
    expect(last.settled).toBe(true);
    expect(last.yawRad).toBeCloseTo(-3);
  });

  it('goes as far in 6 frames of 1/60 s as in 3 of 1/30 s', () => {
    const start = stepFollow(null, at(20, 12.5, 0), 0);
    const target = at(20, 12.5, 1);
    expect(run(start, target, 6, 1 / 60).yawRad).toBeCloseTo(run(start, target, 3, 1 / 30).yawRad);
  });

  it.each([
    ['the south wall', 20, 0],
    ['the west wall, next to the shelves', 0, 12.5],
    ['the east racks', 30.5, 5],
  ])('moves smoothly and stays inside while the robot turns against %s', (_where, x, y) => {
    let state = stepFollow(null, at(x, y), 0);
    let before = viewBehind(at(x, y), state);
    // One turn at the driving speed, 1 rad/s.
    for (let yaw = 0; yaw < 2 * Math.PI; yaw += 1 / 60) {
      const robot = at(x, y, yaw);
      state = stepFollow(state, robot, 1 / 60);
      const view = viewBehind(robot, state);
      const camera = sceneToMap(view.position);
      expect(camera.xM).toBeGreaterThanOrEqual(0);
      expect(camera.yM).toBeGreaterThanOrEqual(0);
      const moved = new Vector3(...view.position).distanceTo(new Vector3(...before.position));
      expect(moved, `yaw ${yaw.toFixed(2)}`).toBeLessThan(0.45);
      before = view;
    }
  });
});

describe('with reduced motion', () => {
  it('never turns, stays between the walls, and always shows the robot and its surroundings', () => {
    const direction = (view: CameraFraming) =>
      new Vector3(...view.target).sub(new Vector3(...view.position));
    const reference = direction(viewFromAbove(at(20, 12.5)));
    for (const robot of EVERYWHERE) {
      const view = viewFromAbove(robot);
      expect(direction(view).distanceTo(reference)).toBeLessThan(1e-9);
      expect(sceneToMap(view.position).yM).toBeGreaterThanOrEqual(0);
      expect(sceneToMap(view.position).yM).toBeLessThanOrEqual(WAREHOUSE.heightM);
      for (const [x, y] of [near(robot, -0.65, 0), near(robot, 2, 0)]) {
        if (y >= 0) {
          expect(Math.abs(onScreen(view, x, y).y), JSON.stringify(robot)).toBeLessThan(1);
        }
      }
    }
    expect(onScreen(viewFromAbove(at(20, 12.5)), 20, 14).y).toBeGreaterThan(0);
  });
});
