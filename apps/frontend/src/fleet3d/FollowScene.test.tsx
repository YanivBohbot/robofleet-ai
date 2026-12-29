import { createRoot, extend, type ReconcilerRoot, type RootState } from '@react-three/fiber';
import { StrictMode, act } from 'react';
import * as THREE from 'three';
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from 'vitest';

import type { Pose, RobotLiveState } from '../api/types';
import { createDrivingReportStore, type DrivingReportStore } from '../control/drivingReport';
import { snapshotFixture } from '../test/fixtures';
import type { DrawnPoses } from './frameOrder';
import { Robot } from './Robot3D';
import { SceneCamera } from './SceneCamera';
import { mapToScene } from './sceneGeometry';
import { readThemeColors } from './themeColors';

/** The robot and the camera in the real react-three-fiber. Only the drawing itself is fake. */

const robotRenders = vi.hoisted(() => ({ count: 0 }));
vi.mock('./RobotModel', () => ({
  RobotModel: () => {
    robotRenders.count += 1;
    return null;
  },
}));

// <Canvas> does it in the app.
extend(THREE as unknown as Parameters<typeof extend>[0]);

const ROBOT_ID = 'rbt-sim-amr-0001';
const drawPicture = vi.fn();
let root: ReconcilerRoot<HTMLCanvasElement>;
let state: RootState;
let store: DrivingReportStore;
let drawnPoses: DrawnPoses;

const pose = (x_m: number, y_m = 12.5, yaw_rad = 0): Pose => ({
  frame_id: 'map',
  x_m,
  y_m,
  yaw_rad,
});

function report(next: Pose) {
  store.set({ status: 'driving', pose: next, velocity: null });
}

function robotAt(polled: Pose | null): RobotLiveState {
  const robot = snapshotFixture().items[0];
  if (robot === undefined) throw new Error('no robot in the fixture');
  return { ...robot, robot_id: ROBOT_ID, pose: polled };
}

interface SceneChanges {
  polled?: Pose | null;
  driven?: boolean;
  followed?: boolean;
  resetToken?: number;
  reducedMotion?: boolean;
}

async function show(changes: SceneChanges = {}) {
  const {
    polled = pose(20),
    driven = true,
    followed = false,
    resetToken = 0,
    reducedMotion = false,
  } = changes;
  await act(async () => {
    const rootStore = root.render(
      <StrictMode>
        <Robot
          robot={robotAt(polled)}
          drivenReport={driven ? store : undefined}
          stale={false}
          selected
          colors={readThemeColors(document.body)}
          reducedMotion={reducedMotion}
          labels={new Map()}
          drawnPoses={drawnPoses}
          onSelect={() => undefined}
        />
        <SceneCamera
          followedId={followed ? ROBOT_ID : null}
          drawnPoses={drawnPoses}
          resetToken={resetToken}
          reducedMotion={reducedMotion}
          minDistanceM={4}
        />
      </StrictMode>,
    );
    await Promise.resolve();
    state = rootStore.getState();
  });
}

function runFor(ms: number) {
  vi.advanceTimersByTime(ms);
}

function drawnX(): number | undefined {
  return drawnPoses.get(ROBOT_ID)?.xM;
}

// One fake clock for the file: react-three-fiber has one frame loop, which must not lose its frame.
beforeAll(() => {
  vi.useFakeTimers();
});
afterAll(() => {
  vi.useRealTimers();
});

beforeEach(async () => {
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true);
  robotRenders.count = 0;
  store = createDrivingReportStore();
  drawnPoses = new Map();
  const canvas = document.createElement('canvas');
  root = createRoot(canvas);
  const renderer = {
    domElement: canvas,
    render: drawPicture,
    setPixelRatio: () => undefined,
    setSize: () => undefined,
    dispose: () => undefined,
    forceContextLoss: () => undefined,
    shadowMap: {},
    xr: { addEventListener: () => undefined, removeEventListener: () => undefined },
  } as unknown as THREE.WebGLRenderer;
  await root.configure({
    frameloop: 'demand',
    gl: renderer,
    size: { width: 856, height: 556, top: 0, left: 0 },
  });
});

afterEach(async () => {
  await act(async () => {
    root.unmount();
    await Promise.resolve();
  });
  runFor(1000);
});

it('moves the driven robot from its reports without any React render', async () => {
  await show();
  runFor(1000);
  expect(drawnX()).toBe(20);
  robotRenders.count = 0;

  for (let x = 20.06; x < 20.6; x += 0.06) {
    report(pose(x));
    runFor(100);
    // At 0.6 m/s, 150 ms is 9 cm.
    expect(x - (drawnX() ?? 0)).toBeLessThan(0.09);
  }
  expect(drawnX()).toBeGreaterThan(20.4);
  expect(robotRenders.count).toBe(0);
});

it('draws nothing while the robot stands still, although its reports go on', async () => {
  await show({ followed: true });
  report(pose(20.5));
  runFor(1500);
  drawPicture.mockClear();
  for (let i = 0; i < 10; i += 1) {
    report(pose(20.5));
    runFor(100);
  }
  expect(drawPicture).not.toHaveBeenCalled();
  report(pose(20.6));
  runFor(100);
  expect(drawPicture).toHaveBeenCalled();
});

it('ignores the polled pose while driving, and goes back to it at the end', async () => {
  await show();
  report(pose(21));
  runFor(500);
  await show({ polled: pose(20.2) });
  runFor(1000);
  expect(drawnX()).toBe(21);
  await show({ polled: pose(20.2), driven: false });
  runFor(3000);
  expect(drawnX()).toBe(20.2);
});

it('draws a driven robot that never sent telemetry', async () => {
  await show({ polled: null });
  runFor(100);
  expect(drawnX()).toBeUndefined();
  report(pose(5));
  runFor(100);
  expect(drawnX()).toBe(5);
});

it('keeps the camera behind the robot, and leaves the view where it is afterwards', async () => {
  await show();
  runFor(500);
  await show({ followed: true });
  report(pose(21));
  runFor(1000);
  expect(state.camera.position.toArray()).toEqual([...mapToScene(14, 12.5, 3.6)]);
  const before = state.camera.quaternion.clone();

  await show({ followed: false });
  runFor(500);
  expect(state.camera.position.x).toBeCloseTo(14);
  expect(state.camera.quaternion.angleTo(before)).toBeLessThan(0.001);

  // "Reset view" turns the camera off and frames the floor, in one render.
  await show({ followed: true });
  runFor(500);
  await show({ followed: false, resetToken: 1 });
  runFor(500);
  expect(state.camera.position.y).toBeGreaterThan(30);
  expect(state.camera.position.x).toBeCloseTo(20);
});

it('never turns the camera with reduced motion', async () => {
  await show({ followed: true, reducedMotion: true });
  report(pose(20, 12.5, 0));
  runFor(200);
  const before = state.camera.quaternion.clone();
  report(pose(21, 12.5, 2));
  runFor(200);
  expect(state.camera.quaternion.angleTo(before)).toBeLessThan(1e-6);
  expect(state.camera.position.x).toBeCloseTo(21);
});
