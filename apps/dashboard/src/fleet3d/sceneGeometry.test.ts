import { Euler, PerspectiveCamera, Vector3 } from 'three';
import { describe, expect, it } from 'vitest';

import { ROUTE_LOOP, WAREHOUSE } from '../floorMap/mapGeometry';
import {
  CAMERA_FOV_DEG,
  GLIDE_TIME_CONSTANT_S,
  MAX_FRAME_DELTA_S,
  SNAP_DISTANCE_M,
  dashLoop,
  frameFloor,
  mapToScene,
  ndcToPixels,
  sceneHeading,
  sceneToMap,
  shortestAngleDelta,
  smoothingFactor,
  stepToward,
  wrapAngle,
  yawToSceneRotationY,
  type PlanarPose,
} from './sceneGeometry';

const DEG = Math.PI / 180;

/**
 * Map heading (cos yaw, sin yaw) in the map frame, carried into the scene by the position
 * transform: an independent reference for the rotation tests.
 */
function mapHeadingInScene(yawRad: number): Vector3 {
  const tip = mapToScene(Math.cos(yawRad), Math.sin(yawRad));
  return new Vector3(...tip);
}

/** Scene +x rotated about +y by the angle the component applies, computed by three.js itself. */
function rotatedForward(yawRad: number): Vector3 {
  return new Vector3(1, 0, 0).applyEuler(new Euler(0, yawToSceneRotationY(yawRad), 0));
}

describe('map frame (REP-103) -> scene (three.js, y up)', () => {
  it('maps (x, y) on the floor to (x, 0, -y)', () => {
    expect(mapToScene(10, 5)).toEqual([10, 0, -5]);
    expect(mapToScene(0, 0)).toEqual([0, 0, -0]);
    expect(mapToScene(3, 4, 1.5)).toEqual([3, 1.5, -4]);
  });

  it('round-trips through sceneToMap', () => {
    expect(sceneToMap(mapToScene(12.5, -3, 0.2))).toEqual({ xM: 12.5, yM: -3, zM: 0.2 });
  });

  it('keeps east as scene +x and puts north at scene -z', () => {
    const origin = new Vector3(...mapToScene(0, 0));
    const east = new Vector3(...mapToScene(1, 0)).sub(origin);
    const north = new Vector3(...mapToScene(0, 1)).sub(origin);
    expect(east.toArray()).toEqual([1, 0, 0]);
    expect(north.x).toBe(0);
    expect(north.z).toBe(-1);
  });

  it('is a proper rotation (keeps handedness): east x north = up', () => {
    const east = new Vector3(...mapToScene(1, 0));
    const north = new Vector3(...mapToScene(0, 1));
    const up = new Vector3().crossVectors(east, north);
    expect(up.toArray()).toEqual([0, 1, 0]);
  });
});

describe('yaw -> rotation about scene +y', () => {
  it('yaw 0 points along +x (east)', () => {
    const forward = rotatedForward(0);
    expect(forward.x).toBeCloseTo(1);
    expect(forward.y).toBeCloseTo(0);
    expect(forward.z).toBeCloseTo(0);
  });

  it('yaw +π/2 points along map +y (north), which is scene -z', () => {
    const forward = rotatedForward(Math.PI / 2);
    expect(forward.x).toBeCloseTo(0);
    expect(forward.z).toBeCloseTo(-1);
  });

  it('matches the map heading carried through the position transform, for any yaw', () => {
    for (const yaw of [0, 0.3, Math.PI / 2, 2.5, Math.PI, -0.7, -Math.PI / 2, -3.1]) {
      const expected = mapHeadingInScene(yaw);
      const actual = rotatedForward(yaw);
      expect(actual.distanceTo(expected)).toBeLessThan(1e-9);
      expect(new Vector3(...sceneHeading(yaw)).distanceTo(expected)).toBeLessThan(1e-9);
    }
  });
});

describe('angles', () => {
  it('wraps into (-π, π]', () => {
    expect(wrapAngle(0)).toBe(0);
    expect(wrapAngle(Math.PI)).toBeCloseTo(Math.PI);
    expect(wrapAngle(-Math.PI)).toBeCloseTo(Math.PI);
    expect(wrapAngle(3 * Math.PI)).toBeCloseTo(Math.PI);
    expect(wrapAngle(270 * DEG)).toBeCloseTo(-90 * DEG);
    expect(wrapAngle(-450 * DEG)).toBeCloseTo(-90 * DEG);
  });

  it('turns +179° -> -179° by +2°, not -358°', () => {
    expect(shortestAngleDelta(179 * DEG, -179 * DEG)).toBeCloseTo(2 * DEG);
    expect(shortestAngleDelta(-179 * DEG, 179 * DEG)).toBeCloseTo(-2 * DEG);
    expect(shortestAngleDelta(10 * DEG, 50 * DEG)).toBeCloseTo(40 * DEG);
  });
});

describe('glide (exponential smoothing)', () => {
  const origin: PlanarPose = { xM: 0, yM: 0, yawRad: 0 };

  it('snaps on the first frame', () => {
    const step = stepToward(null, { xM: 4, yM: 2, yawRad: 1 }, 1 / 60);
    expect(step.pose).toEqual({ xM: 4, yM: 2, yawRad: 1 });
    expect(step.settled).toBe(true);
  });

  it('closes 1 - e^(-dt/tau) of the gap per frame', () => {
    const dt = 1 / 60;
    const step = stepToward(origin, { xM: 2, yM: -1, yawRad: 0 }, dt);
    const alpha = 1 - Math.exp(-dt / GLIDE_TIME_CONSTANT_S);
    expect(step.pose.xM).toBeCloseTo(2 * alpha, 10);
    expect(step.pose.yM).toBeCloseTo(-1 * alpha, 10);
    expect(step.settled).toBe(false);
  });

  it('is frame-rate independent: 2 frames of dt/2 land where 1 frame of dt does', () => {
    const target: PlanarPose = { xM: 3, yM: 1, yawRad: 1 };
    const one = stepToward(origin, target, 0.04).pose;
    const half = stepToward(origin, target, 0.02).pose;
    const two = stepToward(half, target, 0.02).pose;
    expect(two.xM).toBeCloseTo(one.xM, 10);
    expect(two.yM).toBeCloseTo(one.yM, 10);
    expect(two.yawRad).toBeCloseTo(one.yawRad, 10);
  });

  it('turns along the shortest arc across ±180°', () => {
    const from: PlanarPose = { xM: 0, yM: 0, yawRad: 179 * DEG };
    const step = stepToward(from, { xM: 0, yM: 0, yawRad: -179 * DEG }, 0.05);
    // It moves a fraction of +2° (through 180°), never back through 0°.
    const turned = shortestAngleDelta(from.yawRad, step.pose.yawRad);
    expect(turned).toBeGreaterThan(0);
    expect(turned).toBeLessThan(2 * DEG);
    expect(Math.abs(step.pose.yawRad)).toBeGreaterThan(179 * DEG);
  });

  it(`snaps on a jump longer than ${String(SNAP_DISTANCE_M)} m (teleport)`, () => {
    const step = stepToward(origin, { xM: 6, yM: 0, yawRad: 0.5 }, 1 / 60);
    expect(step.pose).toEqual({ xM: 6, yM: 0, yawRad: 0.5 });
    expect(step.settled).toBe(true);
    // ...but glides on a 4 m step.
    expect(stepToward(origin, { xM: 4, yM: 0, yawRad: 0 }, 1 / 60).settled).toBe(false);
  });

  it('snaps with reduced motion', () => {
    const step = stepToward(origin, { xM: 1, yM: 1, yawRad: 1 }, 1 / 60, { reducedMotion: true });
    expect(step.pose).toEqual({ xM: 1, yM: 1, yawRad: 1 });
    expect(step.settled).toBe(true);
  });

  it('settles exactly on the target, so rendering can stop', () => {
    const target: PlanarPose = { xM: 1, yM: 0.5, yawRad: 0.4 };
    let pose: PlanarPose = origin;
    let frames = 0;
    let settled = false;
    while (!settled && frames < 600) {
      ({ pose, settled } = stepToward(pose, target, 1 / 60));
      frames += 1;
    }
    expect(settled).toBe(true);
    expect(pose).toEqual(target);
    // About 2 s at 60 fps for a 1.1 m step.
    expect(frames).toBeLessThan(150);
  });

  it('clamps a long frame delta (first frame after an idle period)', () => {
    expect(smoothingFactor(5)).toBeCloseTo(smoothingFactor(MAX_FRAME_DELTA_S));
    expect(smoothingFactor(-1)).toBe(0);
    expect(smoothingFactor(0.1, 0)).toBe(1);
  });
});

describe('camera framing', () => {
  function project(aspect: number) {
    const framing = frameFloor(WAREHOUSE.widthM, WAREHOUSE.heightM, aspect);
    const camera = new PerspectiveCamera(CAMERA_FOV_DEG, aspect, 0.5, 500);
    camera.position.set(...framing.position);
    camera.lookAt(new Vector3(...framing.target));
    camera.updateMatrixWorld();
    const corners = [
      [0, 0],
      [WAREHOUSE.widthM, 0],
      [WAREHOUSE.widthM, WAREHOUSE.heightM],
      [0, WAREHOUSE.heightM],
    ].map(([x = 0, y = 0]) => new Vector3(...mapToScene(x, y)).project(camera));
    return { framing, corners };
  }

  it('targets the centre of the floor, on the floor', () => {
    expect(frameFloor(40, 25, 1.6).target).toEqual([20, 0, -12.5]);
  });

  it('looks from the south and above, so north is up on screen', () => {
    const { framing, corners } = project(1.6);
    expect(framing.position[1]).toBeGreaterThan(10);
    expect(framing.position[2]).toBeGreaterThan(framing.target[2]);
    const [sw, se, ne, nw] = corners;
    // East is right, north is up (NDC y grows upward).
    expect(se?.x ?? 0).toBeGreaterThan(sw?.x ?? 0);
    expect(nw?.y ?? 0).toBeGreaterThan(sw?.y ?? 0);
    expect(ne?.y ?? 0).toBeGreaterThan(se?.y ?? 0);
  });

  it.each([0.8, 1.2, 1.6, 2.2])('keeps every floor corner in view at aspect %s', (aspect) => {
    const { corners } = project(aspect);
    for (const corner of corners) {
      expect(Math.abs(corner.x)).toBeLessThanOrEqual(1);
      expect(Math.abs(corner.y)).toBeLessThanOrEqual(1);
      expect(corner.z).toBeLessThan(1);
    }
    // ...and is tight: the limiting corner sits close to the edge of the view (margin 1.08).
    const extent = Math.max(...corners.map((c) => Math.max(Math.abs(c.x), Math.abs(c.y))));
    expect(extent).toBeGreaterThan(0.85);
  });
});

describe('floor tape', () => {
  const loop = ROUTE_LOOP.map((name) => WAREHOUSE.waypoints[name]);

  it('dashes the A-B-C-D loop and stays on its edges', () => {
    const dashes = dashLoop(loop, 1, 0.6);
    // A-B is 20 m: 13 dashes (0, 1.6, ..., 19.2), the last one cut to 0.8 m.
    const ab = dashes.filter((d) => d.yM === 5 && d.yawRad === 0);
    expect(ab).toHaveLength(13);
    expect(ab.at(-1)?.lengthM).toBeCloseTo(0.8);
    for (const dash of dashes) {
      const onEdge =
        ((dash.yM === 5 || dash.yM === 20) && dash.xM >= 10 && dash.xM <= 30) ||
        ((dash.xM === 10 || dash.xM === 30) && dash.yM >= 5 && dash.yM <= 20);
      expect(onEdge).toBe(true);
    }
  });

  it('gives each dash the direction of its edge (B -> C runs north)', () => {
    const bc = dashLoop(loop, 1, 0.6).filter((d) => d.xM === 30);
    expect(bc.length).toBeGreaterThan(0);
    for (const dash of bc) {
      expect(dash.yawRad).toBeCloseTo(Math.PI / 2);
    }
  });
});

describe('label placement', () => {
  it('turns NDC into CSS pixels with y down', () => {
    expect(ndcToPixels([0, 0, 0.5], 800, 400)).toEqual({ x: 400, y: 200, visible: true });
    expect(ndcToPixels([-1, 1, 0.5], 800, 400)).toEqual({ x: 0, y: 0, visible: true });
    expect(ndcToPixels([1, -1, 0.5], 800, 400)).toEqual({ x: 800, y: 400, visible: true });
  });

  it('hides points behind the camera or well outside the view', () => {
    expect(ndcToPixels([0, 0, 1.2], 800, 400).visible).toBe(false);
    expect(ndcToPixels([1.5, 0, 0.5], 800, 400).visible).toBe(false);
  });

  it('places a robot label above the robot on screen', () => {
    const framing = frameFloor(WAREHOUSE.widthM, WAREHOUSE.heightM, 1.8);
    const camera = new PerspectiveCamera(CAMERA_FOV_DEG, 1.8, 0.5, 500);
    camera.position.set(...framing.position);
    camera.lookAt(new Vector3(...framing.target));
    camera.updateMatrixWorld();
    const at = (z: number) => {
      const v = new Vector3(...mapToScene(20, 10, z)).project(camera);
      return ndcToPixels([v.x, v.y, v.z], 900, 500);
    };
    expect(at(1.7).y).toBeLessThan(at(0).y);
    expect(at(1.7).x).toBeCloseTo(at(0).x, 0);
  });
});
