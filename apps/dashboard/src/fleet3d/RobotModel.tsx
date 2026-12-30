import { useGLTF } from '@react-three/drei';
import { useThree } from '@react-three/fiber';
import { useLayoutEffect, useMemo } from 'react';
import { Box3, Mesh, type Material, type Object3D } from 'three';

import { fitModel, type ModelFit } from './robotModelFit';

/**
 * glTF robot body: "Rover" by Quaternius, CC0 1.0 (public/models/LICENSE.md). One file, loaded
 * once and shared: every robot draws a `clone()` of the same scene, so the geometry, the texture
 * and the materials are shared (5 robots = 1 geometry set on the GPU).
 *
 * The file is untrusted data: it is only parsed by three's GLTFLoader. Draco and meshopt are off
 * (the file uses neither), so drei never fetches a decoder from a CDN.
 */
export const ROBOT_MODEL_URL = `${import.meta.env.BASE_URL}models/amr-rover.glb`;

/**
 * Length of the model along the heading, in metres, wheels included. The primitive robot is a
 * 1.15 m chassis (1.44 m to the nose tip), about 1.3x a real compact AMR so it reads at fleet
 * scale; the model gets a length in between. Its width (about 1.15 m) and height (about 1.2 m
 * with the mast) follow from its own proportions.
 */
export const ROBOT_MODEL_LENGTH_M = 1.3;

/** The rover drives toward its own +z (windshield and headlights), checked in a render at yaw 0. */
const MODEL_FORWARD = '+z' as const;

/** Narrows to a Mesh with three's default (typed) geometry and material slots. */
function isMesh(node: Object3D): node is Mesh {
  return node instanceof Mesh;
}

/** A mesh's material slot as a list. */
function materialsOf(mesh: Mesh): Material[] {
  return Array.isArray(mesh.material) ? mesh.material : [mesh.material];
}

const USE_DRACO = false;
const USE_MESHOPT = false;

interface Prepared {
  fit: ModelFit;
  /** Translucent twins of the model's materials, for possibly-stale robots (built once). */
  stale: Map<Material, Material>;
}

/** Per loaded scene: the fit and the stale materials, computed once for every robot. */
const prepared = new WeakMap<Object3D, Prepared>();

function prepare(scene: Object3D, staleOpacity: number): Prepared {
  const cached = prepared.get(scene);
  if (cached !== undefined) {
    return cached;
  }
  scene.updateMatrixWorld(true);
  const box = new Box3().setFromObject(scene);
  const fit = fitModel(
    { min: [box.min.x, box.min.y, box.min.z], max: [box.max.x, box.max.y, box.max.z] },
    MODEL_FORWARD,
    ROBOT_MODEL_LENGTH_M,
  );
  const stale = new Map<Material, Material>();
  scene.traverse((node) => {
    if (!isMesh(node)) {
      return;
    }
    for (const material of materialsOf(node)) {
      if (!stale.has(material)) {
        const twin = material.clone();
        twin.transparent = true;
        twin.opacity = staleOpacity;
        twin.depthWrite = false;
        stale.set(material, twin);
      }
    }
  });
  const result = { fit, stale };
  prepared.set(scene, result);
  return result;
}

interface RobotModelProps {
  stale: boolean;
  staleOpacity: number;
}

/** The model, fitted to the robot's local frame (+x forward, on the floor, centred). */
export function RobotModel({ stale, staleOpacity }: RobotModelProps) {
  const { scene } = useGLTF(ROBOT_MODEL_URL, USE_DRACO, USE_MESHOPT);
  const { fit, stale: staleMaterials } = prepare(scene, staleOpacity);
  const invalidate = useThree((state) => state.invalidate);

  // One clone per robot: new Object3D and Mesh nodes, shared geometry and materials.
  const instance = useMemo(() => scene.clone(true), [scene]);

  // Swap materials per mesh of THIS clone only (opaque originals or their shared stale twins).
  useLayoutEffect(() => {
    const originals = new Map<Material, Material>();
    for (const [original, twin] of staleMaterials) {
      originals.set(twin, original);
    }
    instance.traverse((node) => {
      if (!isMesh(node)) {
        return;
      }
      const pick = (material: Material): Material => {
        const opaque = originals.get(material) ?? material;
        return stale ? (staleMaterials.get(opaque) ?? opaque) : opaque;
      };
      node.material = Array.isArray(node.material) ? node.material.map(pick) : pick(node.material);
      node.castShadow = !stale;
      node.receiveShadow = false;
    });
    // frameloop="demand": the model arrives after Suspense, with nothing else asking for a frame.
    invalidate();
  }, [instance, stale, staleMaterials, invalidate]);

  return (
    <group rotation-y={fit.rotationYRad} scale={fit.scale}>
      <primitive object={instance} position={fit.offset} dispose={null} />
    </group>
  );
}

// Start the download as soon as the 3D chunk loads, before the first robot mounts.
useGLTF.preload(ROBOT_MODEL_URL, USE_DRACO, USE_MESHOPT);
