/**
 * Pure geometry of the 3D floor view. Plain numbers only: this module never imports three.js, so
 * it is unit-tested without WebGL and can be imported from the initial bundle.
 *
 * Frames:
 * - Map frame (REP-103, what the API sends): x east, y north, z up. The floor is the x-y plane.
 *   Yaw is a counter-clockwise rotation about +z, 0 = facing east.
 * - Scene frame (three.js): y up. The floor is the x-z plane.
 *
 * The transform is (x, y, z)_map -> (x, z, -y)_scene. It is a proper rotation (-90 degrees about
 * +x), so handedness is kept and a yaw about map +z is the SAME angle about scene +y: rotating the
 * scene's +x by `yaw` about +y gives (cos yaw, 0, -sin yaw), which is the map heading
 * (cos yaw, sin yaw) passed through the transform.
 */

export type Vec3 = readonly [number, number, number];

/** A robot's planar pose in the map frame (SI units). */
export interface PlanarPose {
  xM: number;
  yM: number;
  yawRad: number;
}

/** Map-frame point (metres) -> scene position [x, y, z]. `zM` is the height above the floor. */
export function mapToScene(xM: number, yM: number, zM = 0): Vec3 {
  return [xM, zM, -yM];
}

/** Scene position -> map-frame point (inverse of mapToScene). */
export function sceneToMap([x, y, z]: Vec3): { xM: number; yM: number; zM: number } {
  return { xM: x, yM: -z, zM: y };
}

/** Rotation about scene +y (radians) for a map-frame yaw. Same angle: see the module comment. */
export function yawToSceneRotationY(yawRad: number): number {
  return yawRad;
}

/** Scene direction of a heading: scene +x rotated by `yaw` about +y. */
export function sceneHeading(yawRad: number): Vec3 {
  const angle = yawToSceneRotationY(yawRad);
  return [Math.cos(angle), 0, -Math.sin(angle)];
}

/** Wraps an angle into (-π, π]. */
export function wrapAngle(rad: number): number {
  const twoPi = 2 * Math.PI;
  let wrapped = rad % twoPi;
  if (wrapped <= -Math.PI) {
    wrapped += twoPi;
  } else if (wrapped > Math.PI) {
    wrapped -= twoPi;
  }
  return wrapped;
}

/** Signed shortest turn from `fromRad` to `toRad`, in (-π, π]. +179° -> -179° is +2°. */
export function shortestAngleDelta(fromRad: number, toRad: number): number {
  return wrapAngle(toRad - fromRad);
}

// --- Interpolation ---------------------------------------------------------------------------

/**
 * Time constant of the glide toward the latest pose. Polls arrive about every second; after 1 s a
 * robot has covered 1 - e^(-4), about 98 % of the gap. The drawn pose lags the data by about this
 * much while a robot moves; the fleet table and the detail panel always show the raw values.
 */
export const GLIDE_TIME_CONSTANT_S = 0.25;

/** A jump longer than this (teleport, restart, first frame) snaps instead of gliding. */
export const SNAP_DISTANCE_M = 5;

/**
 * Longest frame step the glide accepts. With on-demand rendering the first frame after an idle
 * period reports the whole idle time as its delta; clamping it keeps that frame a small step.
 */
export const MAX_FRAME_DELTA_S = 0.1;

/** Closer than this, the glide lands exactly on the target and reports itself settled. */
export const SETTLE_DISTANCE_M = 0.002;
export const SETTLE_YAW_RAD = 0.002;

/**
 * Frame-rate-independent exponential smoothing: the fraction of the remaining gap to close in
 * `dtS` seconds. Two frames of dt/2 close exactly as much as one frame of dt.
 */
export function smoothingFactor(dtS: number, timeConstantS = GLIDE_TIME_CONSTANT_S): number {
  if (timeConstantS <= 0) {
    return 1;
  }
  const dt = Math.min(Math.max(dtS, 0), MAX_FRAME_DELTA_S);
  return 1 - Math.exp(-dt / timeConstantS);
}

export interface GlideOptions {
  /** prefers-reduced-motion: always snap to the target. */
  reducedMotion?: boolean;
  timeConstantS?: number;
  snapDistanceM?: number;
}

export interface GlideStep {
  pose: PlanarPose;
  /** True once the drawn pose equals the target: no further frame is needed. */
  settled: boolean;
}

/**
 * One frame of the glide from the drawn pose toward the latest pose. `current` is null before the
 * first frame. Position closes the gap exponentially; yaw turns along the shortest arc.
 */
export function stepToward(
  current: PlanarPose | null,
  target: PlanarPose,
  dtS: number,
  options: GlideOptions = {},
): GlideStep {
  const snapped: GlideStep = {
    pose: { xM: target.xM, yM: target.yM, yawRad: wrapAngle(target.yawRad) },
    settled: true,
  };
  if (current === null || options.reducedMotion === true) {
    return snapped;
  }
  const dx = target.xM - current.xM;
  const dy = target.yM - current.yM;
  const distance = Math.hypot(dx, dy);
  if (distance > (options.snapDistanceM ?? SNAP_DISTANCE_M)) {
    return snapped;
  }
  const dYaw = shortestAngleDelta(current.yawRad, target.yawRad);
  const alpha = smoothingFactor(dtS, options.timeConstantS);
  const remaining = 1 - alpha;
  if (distance * remaining < SETTLE_DISTANCE_M && Math.abs(dYaw) * remaining < SETTLE_YAW_RAD) {
    return snapped;
  }
  return {
    pose: {
      xM: current.xM + dx * alpha,
      yM: current.yM + dy * alpha,
      yawRad: wrapAngle(current.yawRad + dYaw * alpha),
    },
    settled: false,
  };
}

// --- Camera framing --------------------------------------------------------------------------

export interface CameraFraming {
  /** Orbit target: the centre of the floor, on the floor. */
  target: Vec3;
  position: Vec3;
}

/** Default camera: vertical field of view and elevation above the floor. */
export const CAMERA_FOV_DEG = 40;
export const CAMERA_ELEVATION_RAD = (58 * Math.PI) / 180;

/**
 * Camera that shows the whole widthM x heightM floor: placed south of the floor centre (scene +z)
 * and above it, looking north, so north is up and east is right on screen, like the 2D map.
 *
 * The distance is the smallest one that keeps every floor corner inside the view frustum, times
 * `margin` (head-room for the robots and labels). For a corner at offset v from the target, with
 * the camera's forward f, right r and up u, its view-space depth is d + v.f; it is inside when
 * |v.r| <= (d + v.f) tan(hfov/2) and |v.u| <= (d + v.f) tan(vfov/2).
 */
export function frameFloor(
  widthM: number,
  heightM: number,
  aspect: number,
  fovDeg = CAMERA_FOV_DEG,
  elevationRad = CAMERA_ELEVATION_RAD,
  margin = 1.08,
): CameraFraming {
  const target = mapToScene(widthM / 2, heightM / 2);
  const tanV = Math.tan((fovDeg * Math.PI) / 360);
  const tanH = tanV * (aspect > 0 ? aspect : 1);

  // Unit vector from the target toward the camera; forward is its opposite.
  const back: Vec3 = [0, Math.sin(elevationRad), Math.cos(elevationRad)];
  const forward: Vec3 = [0, -back[1], -back[2]];
  const right: Vec3 = [1, 0, 0];
  // up = right x forward
  const up: Vec3 = [0, -forward[2], forward[1]];

  let distance = 0;
  for (const [cx, cy] of [
    [0, 0],
    [widthM, 0],
    [widthM, heightM],
    [0, heightM],
  ] as const) {
    const corner = mapToScene(cx, cy);
    const v: Vec3 = [corner[0] - target[0], corner[1] - target[1], corner[2] - target[2]];
    const along = dot(v, forward);
    distance = Math.max(
      distance,
      Math.abs(dot(v, right)) / tanH - along,
      Math.abs(dot(v, up)) / tanV - along,
    );
  }
  distance *= margin;
  return {
    target,
    position: [
      target[0] + back[0] * distance,
      target[1] + back[1] * distance,
      target[2] + back[2] * distance,
    ],
  };
}

function dot(a: Vec3, b: Vec3): number {
  return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

// --- Floor tape ------------------------------------------------------------------------------

/** One dash of floor tape: centre and length in the map frame, and its direction as a yaw. */
export interface Dash {
  xM: number;
  yM: number;
  lengthM: number;
  yawRad: number;
}

/**
 * Splits the closed polyline through `points` into dashes (`dashM` on, `gapM` off, restarting at
 * each corner), like the dashed tape of the 2D map.
 */
export function dashLoop(
  points: readonly (readonly [number, number])[],
  dashM: number,
  gapM: number,
): Dash[] {
  const dashes: Dash[] = [];
  points.forEach((from, index) => {
    const to = points[(index + 1) % points.length] ?? from;
    const dx = to[0] - from[0];
    const dy = to[1] - from[1];
    const length = Math.hypot(dx, dy);
    if (length === 0) {
      return;
    }
    const ux = dx / length;
    const uy = dy / length;
    const yawRad = Math.atan2(dy, dx);
    for (let start = 0; start < length; start += dashM + gapM) {
      const dashLength = Math.min(dashM, length - start);
      const mid = start + dashLength / 2;
      dashes.push({ xM: from[0] + ux * mid, yM: from[1] + uy * mid, lengthM: dashLength, yawRad });
    }
  });
  return dashes;
}

// --- Labels ----------------------------------------------------------------------------------

/**
 * Normalised device coordinates (what Vector3.project returns: x right, y UP, both in [-1, 1]
 * inside the view) -> CSS pixels from the top-left of a width x height canvas (y DOWN). `visible`
 * is false outside the view or behind the camera.
 */
export function ndcToPixels(
  ndc: Vec3,
  width: number,
  height: number,
): { x: number; y: number; visible: boolean } {
  const [nx, ny, nz] = ndc;
  return {
    x: ((nx + 1) / 2) * width,
    y: ((1 - ny) / 2) * height,
    visible: nz > -1 && nz < 1 && Math.abs(nx) <= 1.05 && Math.abs(ny) <= 1.05,
  };
}
