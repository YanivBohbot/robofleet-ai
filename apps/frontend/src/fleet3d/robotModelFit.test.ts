import { Euler, Vector3 } from 'three';
import { describe, expect, it } from 'vitest';

import { fitModel, footprintRadiusM, type ModelBounds, type ModelForward } from './robotModelFit';

/** Bounds of public/models/amr-rover.glb after its node transforms (scale 100, -90° about x),
 * rounded: wheels stick out past the body, so they set the footprint. */
const ROVER: ModelBounds = { min: [-2.3, -0.17, -2.6], max: [2.3, 4.7, 2.6] };

/** Model axis vector, rotated about +y by the fit's rotation, computed by three.js itself. */
function forwardAfterFit(forward: ModelForward): Vector3 {
  const axis = {
    '+x': new Vector3(1, 0, 0),
    '-x': new Vector3(-1, 0, 0),
    '+z': new Vector3(0, 0, 1),
    '-z': new Vector3(0, 0, -1),
  }[forward];
  return axis.applyEuler(new Euler(0, fitModel(ROVER, forward, 1).rotationYRad, 0));
}

describe('fitModel', () => {
  it.each<ModelForward>(['+x', '-x', '+z', '-z'])(
    "turns the model's %s axis onto local +x (the robot's heading)",
    (forward) => {
      const turned = forwardAfterFit(forward);
      expect(turned.x).toBeCloseTo(1, 10);
      expect(turned.y).toBeCloseTo(0, 10);
      expect(turned.z).toBeCloseTo(0, 10);
    },
  );

  it('scales uniformly so the length along the heading is the target length', () => {
    const fit = fitModel(ROVER, '+z', 1.3);
    expect(fit.scale).toBeCloseTo(1.3 / 5.2, 10);
    expect(fit.lengthM).toBe(1.3);
    // Width and height follow the model's proportions (never stretched).
    expect(fit.widthM).toBeCloseTo(4.6 * fit.scale, 10);
    expect(fit.heightM).toBeCloseTo(4.87 * fit.scale, 10);
  });

  it('centres the footprint on the origin and puts the lowest point on the floor', () => {
    const fit = fitModel({ min: [1, -0.5, -3], max: [3, 2, 1] }, '+z', 2);
    expect(fit.offset).toEqual([-2, 0.5, 1]);
    // After the offset the bounds are centred in x and z and start at y = 0.
    expect(1 + fit.offset[0]).toBe(-(3 + fit.offset[0]));
    expect(-0.5 + fit.offset[1]).toBe(0);
  });

  it('uses the x extent as the length when the model drives along x', () => {
    const fit = fitModel({ min: [-2, 0, -1], max: [2, 1, 1] }, '-x', 1);
    expect(fit.scale).toBeCloseTo(0.25, 10);
    expect(fit.widthM).toBeCloseTo(0.5, 10);
  });

  it('stays inside the click target and the selection ring of Warehouse3D', () => {
    const radius = footprintRadiusM(fitModel(ROVER, '+z', 1.3));
    expect(radius).toBeLessThan(0.95); // hit cylinder radius
    expect(radius).toBeLessThan(1.05); // selection ring inner radius
  });

  it('rejects an empty model or target', () => {
    expect(() => fitModel({ min: [0, 0, 0], max: [1, 1, 0] }, '+z', 1)).toThrow(RangeError);
    expect(() => fitModel(ROVER, '+z', 0)).toThrow(RangeError);
  });
});
