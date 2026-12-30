import { WAREHOUSE } from '../floorMap/mapGeometry';
import {
  mapToScene,
  shortestAngleDelta,
  smoothingFactor,
  wrapAngle,
  type CameraFraming,
  type PlanarPose,
} from './sceneGeometry';
import { RACK_RUNS, SHELF_UNITS, rackRect, shelfRect, type Rect } from './warehouseLayout';

/**
 * Where the camera is when it follows a robot. Plain numbers in the map frame, no three.js.
 *
 * It sits behind and above the robot and looks at the floor ahead of it: forward is up on the
 * screen and left is left. A wall or a rack behind the robot brings it closer, and then higher.
 */

const FAR_M = 7;
/** Under the roof trusses, which hang down to 3.8 m. */
const FAR_HEIGHT_M = 3.6;
/** Right above the robot. Under the 5 m walls, above the 4 m racks. */
const NEAR_HEIGHT_M = 4.4;
const FAR_LOOK_AHEAD_M = 5;
const NEAR_LOOK_AHEAD_M = 0.8;

const WALL_GAP_M = 0.6;
/**
 * Along a wall, a small turn puts the point behind the robot just outside. This much is allowed
 * before the camera comes closer, and it is then moved sideways: without it, the view would jump.
 */
const WALL_SLACK_M = 0.5;
const RACK_GAP_M = 0.3;
/** So that the view does not pass right along the side of a rack. */
const RACK_SIDE_M = 0.2;

const YAW_TIME_CONSTANT_S = 0.15;
const DISTANCE_TIME_CONSTANT_S = 0.3;
const SETTLED_RAD = 0.002;
const SETTLED_M = 0.005;

/** Only what is tall enough to hide the robot. The pallets, cones and chargers are low. */
const TALL_ITEMS: readonly Rect[] = [...RACK_RUNS.map(rackRect), ...SHELF_UNITS.map(shelfRect)].map(
  ({ xMin, xMax, yMin, yMax }) => ({
    xMin: xMin - RACK_SIDE_M,
    xMax: xMax + RACK_SIDE_M,
    yMin: yMin - RACK_SIDE_M,
    yMax: yMax + RACK_SIDE_M,
  }),
);

/** What is smoothed from one frame to the next. The robot's position is not: it never drifts. */
export interface FollowState {
  yawRad: number;
  /** Room behind the robot before a wall, a rack or a shelf, at most FAR_M. */
  roomM: number;
  /** Nothing more to do while the robot stands still. */
  settled: boolean;
}

/** One frame. `previous` is null at the first one, which goes straight behind the robot. */
export function stepFollow(
  previous: FollowState | null,
  robot: PlanarPose,
  dtS: number,
): FollowState {
  if (previous === null) {
    const yawRad = wrapAngle(robot.yawRad);
    return { yawRad, roomM: roomBehind(robot, yawRad), settled: true };
  }
  const turn = shortestAngleDelta(previous.yawRad, robot.yawRad);
  const turned = turn * smoothingFactor(dtS, YAW_TIME_CONSTANT_S);
  const isTurned = Math.abs(turn - turned) < SETTLED_RAD;
  const yawRad = wrapAngle(isTurned ? robot.yawRad : previous.yawRad + turned);

  const room = roomBehind(robot, yawRad);
  const change = room - previous.roomM;
  const moved = change * smoothingFactor(dtS, DISTANCE_TIME_CONSTANT_S);
  const isMoved = Math.abs(change - moved) < SETTLED_M;
  return {
    yawRad,
    roomM: isMoved ? room : previous.roomM + moved,
    settled: isTurned && isMoved,
  };
}

/** The camera for this state: always between the walls, also while the room is smoothed. */
export function viewBehind(robot: PlanarPose, { yawRad, roomM }: FollowState): CameraFraming {
  const forwardX = Math.cos(yawRad);
  const forwardY = Math.sin(yawRad);
  const cameraX = clamp(robot.xM - roomM * forwardX, axisLimits(robot.xM, WAREHOUSE.widthM));
  const cameraY = clamp(robot.yM - roomM * forwardY, axisLimits(robot.yM, WAREHOUSE.heightM));

  const share = Math.min(Math.hypot(cameraX - robot.xM, cameraY - robot.yM) / FAR_M, 1);
  const height = NEAR_HEIGHT_M + share * (FAR_HEIGHT_M - NEAR_HEIGHT_M);
  // Squared: at mid-distance the robot would otherwise leave the bottom of the picture.
  const lookAhead = NEAR_LOOK_AHEAD_M + share ** 2 * (FAR_LOOK_AHEAD_M - NEAR_LOOK_AHEAD_M);
  return {
    position: mapToScene(cameraX, cameraY, height),
    target: mapToScene(robot.xM + lookAhead * forwardX, robot.yM + lookAhead * forwardY),
  };
}

const ABOVE_HEIGHT_M = 10;
const ABOVE_OFFSET_M = 2.7;

/**
 * With reduced motion the camera moves and never turns: north stays up, as on the 2D map. The
 * robot can go any way, so the camera is high enough to see the floor all around it. It stays
 * between the walls, but above the roof trusses.
 */
export function viewFromAbove(robot: PlanarPose): CameraFraming {
  const cameraY = Math.max(robot.yM - ABOVE_OFFSET_M, 0);
  return {
    position: mapToScene(robot.xM, cameraY, ABOVE_HEIGHT_M),
    target: mapToScene(robot.xM, cameraY + ABOVE_OFFSET_M),
  };
}

type Limits = readonly [low: number, high: number];

/** Where the camera may be on one axis. A robot against a wall may have it right above. */
function axisLimits(robotM: number, sizeM: number): Limits {
  return [Math.min(WALL_GAP_M, robotM), Math.max(sizeM - WALL_GAP_M, robotM)];
}

function clamp(value: number, [low, high]: Limits): number {
  return Math.min(Math.max(value, low), high);
}

/** How far one can go from `start` before the wall of this axis. */
function roomOnAxis(start: number, direction: number, [low, high]: Limits): number {
  if (direction === 0) {
    return Infinity;
  }
  const room = direction > 0 ? high - start : start - low;
  return (room + WALL_SLACK_M) / Math.abs(direction);
}

function roomBehind(robot: PlanarPose, yawRad: number): number {
  const backX = -Math.cos(yawRad);
  const backY = -Math.sin(yawRad);
  const room = Math.min(
    FAR_M,
    roomOnAxis(robot.xM, backX, axisLimits(robot.xM, WAREHOUSE.widthM)),
    roomOnAxis(robot.yM, backY, axisLimits(robot.yM, WAREHOUSE.heightM)),
    ...TALL_ITEMS.map((rect) => distanceToRect(robot, backX, backY, rect) - RACK_GAP_M),
  );
  return Math.max(room, 0);
}

/** Along a direction (a unit vector): 0 inside the rectangle, Infinity if it is never met. */
function distanceToRect(from: PlanarPose, dirX: number, dirY: number, rect: Rect): number {
  const [enterX, leaveX] = crossing(from.xM, dirX, rect.xMin, rect.xMax);
  const [enterY, leaveY] = crossing(from.yM, dirY, rect.yMin, rect.yMax);
  const enter = Math.max(enterX, enterY, 0);
  return enter <= Math.min(leaveX, leaveY) ? enter : Infinity;
}

/** Between which distances one is between `min` and `max` on this axis. */
function crossing(start: number, direction: number, min: number, max: number): [number, number] {
  if (direction === 0) {
    return start >= min && start <= max ? [-Infinity, Infinity] : [Infinity, -Infinity];
  }
  const a = (min - start) / direction;
  const b = (max - start) / direction;
  return a < b ? [a, b] : [b, a];
}
