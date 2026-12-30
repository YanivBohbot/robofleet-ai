/**
 * Pure maths that fits the glTF robot model onto the robot's local frame. Plain numbers only (no
 * three.js import), so it is unit-tested without WebGL.
 *
 * Robot local frame (the same as the primitive robot in Warehouse3D): +x is the robot's forward
 * (its yaw, REP-103 heading once the group is rotated), +y is up, the origin is the centre of the
 * footprint on the floor.
 *
 * The model is placed with two nested transforms:
 *   outer: rotation about +y by `rotationYRad`, then uniform `scale`;
 *   inner: translation by `offset` (in model units), which centres the footprint and puts the
 *          lowest point (wheel bottoms) on the floor.
 */

import type { Vec3 } from './sceneGeometry';

/** Axis-aligned bounds of the model in its own units (from three's Box3, after node transforms). */
export interface ModelBounds {
  min: Vec3;
  max: Vec3;
}

/** Which model axis points the way the robot drives. */
export type ModelForward = '+x' | '-x' | '+z' | '-z';

export interface ModelFit {
  /** Rotation about +y (radians) that turns the model's forward axis onto local +x. */
  rotationYRad: number;
  /** Uniform scale, model units -> metres. */
  scale: number;
  /** Translation in model units, applied before the scale. */
  offset: Vec3;
  /** Resulting footprint in metres: along the heading and across it. */
  lengthM: number;
  widthM: number;
  heightM: number;
}

/**
 * Rotation about +y that maps each forward axis onto +x. A rotation by θ about +y sends
 * (x, z) to (x cos θ + z sin θ, -x sin θ + z cos θ), so +z needs θ = +π/2 and -z needs -π/2.
 */
const FORWARD_ROTATION: Record<ModelForward, number> = {
  '+x': 0,
  '-x': Math.PI,
  '+z': Math.PI / 2,
  '-z': -Math.PI / 2,
};

/**
 * Uniform scale so the model's length along its forward axis is `lengthM`, centred on the origin,
 * resting on the floor. The width and height follow from the model's own proportions (never
 * stretched).
 */
export function fitModel(bounds: ModelBounds, forward: ModelForward, lengthM: number): ModelFit {
  const size: Vec3 = [
    bounds.max[0] - bounds.min[0],
    bounds.max[1] - bounds.min[1],
    bounds.max[2] - bounds.min[2],
  ];
  const alongX = forward === '+x' || forward === '-x';
  const length = alongX ? size[0] : size[2];
  const width = alongX ? size[2] : size[0];
  if (!(length > 0) || !(lengthM > 0)) {
    throw new RangeError('fitModel needs a model with a positive length and a positive target');
  }
  const scale = lengthM / length;
  return {
    rotationYRad: FORWARD_ROTATION[forward],
    scale,
    offset: [
      -(bounds.min[0] + bounds.max[0]) / 2,
      -bounds.min[1],
      -(bounds.min[2] + bounds.max[2]) / 2,
    ],
    lengthM,
    widthM: width * scale,
    heightM: size[1] * scale,
  };
}

/** Radius of the smallest circle about the origin that holds the fitted footprint. */
export function footprintRadiusM(fit: ModelFit): number {
  return Math.hypot(fit.lengthM / 2, fit.widthM / 2);
}
