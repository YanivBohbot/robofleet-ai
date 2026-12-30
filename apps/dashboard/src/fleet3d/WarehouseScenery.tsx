import { useGLTF } from '@react-three/drei';
import { useThree } from '@react-three/fiber';
import { Suspense, memo, useLayoutEffect, useMemo, useRef, type RefObject } from 'react';
import {
  Box3,
  BufferGeometry,
  DataTexture,
  LinearFilter,
  LinearMipmapLinearFilter,
  Mesh,
  Object3D,
  PlaneGeometry,
  RepeatWrapping,
  type InstancedMesh,
  type Material,
} from 'three';

import { WAREHOUSE } from '../floorMap/mapGeometry';
import { ModelBoundary } from './ModelBoundary';
import { mapToScene, type Vec3 } from './sceneGeometry';
import type { ThemeColors } from './themeColors';
import {
  BAY_WIDTH_M,
  CEILING_HEIGHT_M,
  CHARGER_DEPTH_M,
  CHARGER_HEIGHT_M,
  CHARGER_WIDTH_M,
  DOCK_ZONE,
  DOCK_ZONE_BAND_M,
  DOOR_HEIGHT_M,
  DOORS,
  LANES,
  LIGHTS,
  LOW_WALL_HEIGHT_M,
  PROPS,
  RACK_DEPTH_M,
  RACK_HEIGHT_M,
  RACK_LEVELS_M,
  RACK_RUNS,
  SHELF_SIZE_M,
  SHELF_UNITS,
  WALL_HEIGHT_M,
  WALL_THICKNESS_M,
  laneRect,
  loadingZoneRect,
  palletSlots,
  seededRandom,
  type Rect,
} from './warehouseLayout';

/**
 * Decorative warehouse around the robots: walls, loading doors, pallet racking with pallets and
 * cartons, shelving, props, floor markings and roof trusses with lamps. Layout and clearances are
 * in warehouseLayout.ts (tested: nothing solid within 1.5 m of anywhere a robot can drive).
 *
 * Cost: every repeated item is ONE InstancedMesh per material (pallets, cartons, uprights...), so
 * the whole scenery is a few dozen draw calls. glTF models (CC0, public/models/LICENSE.md) are
 * loaded once; each one sits in its own error boundary, so a missing file only removes that prop.
 */

const W = WAREHOUSE.widthM;
const H = WAREHOUSE.heightM;
const MODEL = (name: string) => `${import.meta.env.BASE_URL}models/${name}.glb`;
const URLS = {
  pallet: MODEL('pallet'),
  carton: MODEL('carton'),
  cartonStack: MODEL('carton-stack'),
  shelf: MODEL('shelf'),
  lamp: MODEL('ceiling-light'),
  truss: MODEL('roof-truss'),
  doorFrame: MODEL('dock-door-frame'),
  cone: MODEL('traffic-cone'),
} as const;

/** Steel racking colours (fixed: real racking is painted, whatever the dashboard theme). */
const UPRIGHT_COLOR = '#2f5f8f';
const BEAM_COLOR = '#e2742b';
const LANE_COLOR = '#e3b512';
const HATCH_RGB = [226, 178, 18] as const;

// --- Textures (generated, no image files) ------------------------------------------------------

let concrete: DataTexture | null = null;

/** Tileable concrete mottling, multiplied with the floor colour (so it follows the theme). */
export function concreteTexture(): DataTexture {
  if (concrete !== null) {
    return concrete;
  }
  const size = 128;
  const cells = 8;
  const random = seededRandom(11);
  const lattice = Array.from({ length: cells * cells }, () => random());
  const at = (i: number, j: number) => lattice[(i % cells) + (j % cells) * cells] ?? 0;
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const u = (x / size) * cells;
      const v = (y / size) * cells;
      const i = Math.floor(u);
      const j = Math.floor(v);
      const fu = u - i;
      const fv = v - j;
      const coarse =
        at(i, j) * (1 - fu) * (1 - fv) +
        at(i + 1, j) * fu * (1 - fv) +
        at(i, j + 1) * (1 - fu) * fv +
        at(i + 1, j + 1) * fu * fv;
      const value = Math.round(255 * (0.93 + 0.05 * coarse + 0.02 * random()));
      const offset = (y * size + x) * 4;
      data[offset] = value;
      data[offset + 1] = value;
      data[offset + 2] = value;
      data[offset + 3] = 255;
    }
  }
  const texture = new DataTexture(data, size, size);
  texture.wrapS = RepeatWrapping;
  texture.wrapT = RepeatWrapping;
  texture.repeat.set(W / 5, H / 5);
  texture.magFilter = LinearFilter;
  texture.minFilter = LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.needsUpdate = true;
  concrete = texture;
  return texture;
}

let hatch: DataTexture | null = null;

/** Diagonal yellow stripes on transparent, one period per texture repeat. */
function hatchTexture(): DataTexture {
  if (hatch !== null) {
    return hatch;
  }
  const size = 32;
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y += 1) {
    for (let x = 0; x < size; x += 1) {
      const offset = (y * size + x) * 4;
      const stripe = (x + y) % size < size / 2;
      data[offset] = HATCH_RGB[0];
      data[offset + 1] = HATCH_RGB[1];
      data[offset + 2] = HATCH_RGB[2];
      data[offset + 3] = stripe ? 230 : 0;
    }
  }
  const texture = new DataTexture(data, size, size);
  texture.wrapS = RepeatWrapping;
  texture.wrapT = RepeatWrapping;
  texture.magFilter = LinearFilter;
  texture.minFilter = LinearMipmapLinearFilter;
  texture.generateMipmaps = true;
  texture.needsUpdate = true;
  hatch = texture;
  return texture;
}

/** A floor plane whose UVs repeat the hatch every `periodM` metres (one shared texture). */
function hatchGeometry(widthM: number, depthM: number, periodM = 0.7): PlaneGeometry {
  const geometry = new PlaneGeometry(widthM, depthM);
  const uv = geometry.getAttribute('uv');
  for (let i = 0; i < uv.count; i += 1) {
    uv.setXY(i, (uv.getX(i) * widthM) / periodM, (uv.getY(i) * depthM) / periodM);
  }
  return geometry;
}

// --- Instancing helpers -----------------------------------------------------------------------

/** A box in the scene frame: centre and size (x, y, z), optional rotation about +y. */
interface Box {
  center: Vec3;
  size: Vec3;
  rotationY?: number;
}

/** Map rectangle + height range -> scene box. */
function rectBox(rect: Rect, yMin: number, yMax: number): Box {
  const [cx, , cz] = mapToScene((rect.xMin + rect.xMax) / 2, (rect.yMin + rect.yMax) / 2);
  return {
    center: [cx, (yMin + yMax) / 2, cz],
    size: [rect.xMax - rect.xMin, yMax - yMin, rect.yMax - rect.yMin],
  };
}

function useInstanceMatrices(
  mesh: RefObject<InstancedMesh | null>,
  count: number,
  write: (dummy: Object3D, index: number) => void,
) {
  const invalidate = useThree((state) => state.invalidate);
  useLayoutEffect(() => {
    const instances = mesh.current;
    if (instances === null) {
      return;
    }
    const dummy = new Object3D();
    for (let index = 0; index < count; index += 1) {
      dummy.position.set(0, 0, 0);
      dummy.rotation.set(0, 0, 0);
      dummy.scale.set(1, 1, 1);
      write(dummy, index);
      dummy.updateMatrix();
      instances.setMatrixAt(index, dummy.matrix);
    }
    instances.instanceMatrix.needsUpdate = true;
    instances.computeBoundingSphere();
    invalidate();
  }, [mesh, count, write, invalidate]);
}

/** Many boxes of one colour: one draw call. */
function Boxes({
  boxes,
  color,
  castShadow = false,
  emissive = false,
  panel = false,
}: {
  boxes: readonly Box[];
  color: string;
  castShadow?: boolean;
  emissive?: boolean;
  /** One-sided planes (size z ignored) instead of boxes. */
  panel?: boolean;
}) {
  const mesh = useRef<InstancedMesh>(null);
  const write = useMemo(
    () => (dummy: Object3D, index: number) => {
      const box = boxes[index];
      if (box === undefined) {
        return;
      }
      dummy.position.set(...box.center);
      dummy.rotation.y = box.rotationY ?? 0;
      dummy.scale.set(...box.size);
    },
    [boxes],
  );
  useInstanceMatrices(mesh, boxes.length, write);
  return (
    <instancedMesh
      ref={mesh}
      args={[undefined, undefined, boxes.length]}
      castShadow={castShadow}
      receiveShadow
    >
      {panel ? <planeGeometry args={[1, 1]} /> : <boxGeometry args={[1, 1, 1]} />}
      {emissive ? <meshBasicMaterial color={color} /> : <meshLambertMaterial color={color} />}
    </instancedMesh>
  );
}

interface Part {
  geometry: BufferGeometry;
  material: Material;
}

interface PreparedModel {
  parts: Part[];
  /** Bounds of the whole model (after its own node transforms). */
  min: Vec3;
  size: Vec3;
}

const preparedModels = new WeakMap<Object3D, PreparedModel>();

/** Bakes each mesh's node transform into a copy of its geometry, once per loaded model. */
function prepareModel(scene: Object3D): PreparedModel {
  const cached = preparedModels.get(scene);
  if (cached !== undefined) {
    return cached;
  }
  scene.updateMatrixWorld(true);
  const parts: Part[] = [];
  scene.traverse((node) => {
    if (node instanceof Mesh) {
      const geometry = (node.geometry as BufferGeometry).clone();
      geometry.applyMatrix4(node.matrixWorld);
      parts.push({ geometry, material: node.material as Material });
    }
  });
  const box = new Box3().setFromObject(scene);
  const prepared: PreparedModel = {
    parts,
    min: [box.min.x, box.min.y, box.min.z],
    size: [box.max.x - box.min.x, box.max.y - box.min.y, box.max.z - box.min.z],
  };
  preparedModels.set(scene, prepared);
  return prepared;
}

/**
 * Where one copy of a model goes: `base` is the scene point under the centre of its footprint,
 * `size` the box (model axes, before `rotationY`) it is stretched to fit, or `scale` a uniform
 * scale instead.
 */
interface Placement {
  base: Vec3;
  rotationY?: number;
  size?: Vec3;
  scale?: number;
}

function ModelPart({
  part,
  model,
  placements,
  castShadow,
}: {
  part: Part;
  model: PreparedModel;
  placements: readonly Placement[];
  castShadow: boolean;
}) {
  const mesh = useRef<InstancedMesh>(null);
  const write = useMemo(
    () => (dummy: Object3D, index: number) => {
      const placement = placements[index];
      if (placement === undefined) {
        return;
      }
      const scale: Vec3 =
        placement.size === undefined
          ? [placement.scale ?? 1, placement.scale ?? 1, placement.scale ?? 1]
          : [
              placement.size[0] / model.size[0],
              placement.size[1] / model.size[1],
              placement.size[2] / model.size[2],
            ];
      // Offset (model units) that puts the footprint centre, bottom, at the local origin.
      const offset: Vec3 = [
        -(model.min[0] + model.size[0] / 2),
        -model.min[1],
        -(model.min[2] + model.size[2] / 2),
      ];
      const angle = placement.rotationY ?? 0;
      const ox = offset[0] * scale[0];
      const oz = offset[2] * scale[2];
      dummy.position.set(
        placement.base[0] + ox * Math.cos(angle) + oz * Math.sin(angle),
        placement.base[1] + offset[1] * scale[1],
        placement.base[2] - ox * Math.sin(angle) + oz * Math.cos(angle),
      );
      dummy.rotation.y = angle;
      dummy.scale.set(...scale);
    },
    [placements, model],
  );
  useInstanceMatrices(mesh, placements.length, write);
  return (
    <instancedMesh
      ref={mesh}
      args={[part.geometry, part.material, placements.length]}
      castShadow={castShadow}
      receiveShadow
      dispose={null}
    />
  );
}

function InstancedModelInner({
  url,
  placements,
  castShadow,
}: {
  url: string;
  placements: readonly Placement[];
  castShadow: boolean;
}) {
  const { scene } = useGLTF(url, false, false);
  const model = prepareModel(scene);
  return (
    <>
      {model.parts.map((part, index) => (
        <ModelPart
          key={index}
          part={part}
          model={model}
          placements={placements}
          castShadow={castShadow}
        />
      ))}
    </>
  );
}

/** One glTF model drawn many times (one draw call per material). Nothing if it fails to load. */
function InstancedModel({
  url,
  placements,
  castShadow = false,
}: {
  url: string;
  placements: readonly Placement[];
  castShadow?: boolean;
}) {
  if (placements.length === 0) {
    return null;
  }
  return (
    <ModelBoundary fallback={null}>
      <Suspense fallback={null}>
        <InstancedModelInner url={url} placements={placements} castShadow={castShadow} />
      </Suspense>
    </ModelBoundary>
  );
}

// --- Layout -> boxes and placements (computed once) -------------------------------------------

const PALLET_SIZE: Vec3 = [1.2, 0.14, 1.0];
const BEAM_HEIGHT_M = 0.12;
const UPRIGHT_M = 0.09;

function rackParts() {
  const uprights: Box[] = [];
  const beams: Box[] = [];
  for (const run of RACK_RUNS) {
    for (let row = 0; row < run.deep; row += 1) {
      for (const face of [0.04, RACK_DEPTH_M - 0.04]) {
        const across = row * RACK_DEPTH_M + face;
        for (let bay = 0; bay <= run.bays; bay += 1) {
          const along = bay * BAY_WIDTH_M;
          const [x, y] =
            run.along === 'y' ? [run.x + across, run.y + along] : [run.x + along, run.y + across];
          const [sx, , sz] = mapToScene(x, y);
          uprights.push({
            center: [sx, RACK_HEIGHT_M / 2, sz],
            size: [UPRIGHT_M, RACK_HEIGHT_M, UPRIGHT_M],
          });
        }
        for (let bay = 0; bay < run.bays; bay += 1) {
          const along = (bay + 0.5) * BAY_WIDTH_M;
          const [x, y] =
            run.along === 'y' ? [run.x + across, run.y + along] : [run.x + along, run.y + across];
          const [sx, , sz] = mapToScene(x, y);
          for (const level of RACK_LEVELS_M.slice(1)) {
            beams.push({
              center: [sx, level - BEAM_HEIGHT_M / 2, sz],
              size:
                run.along === 'y'
                  ? [0.06, BEAM_HEIGHT_M, BAY_WIDTH_M]
                  : [BAY_WIDTH_M, BEAM_HEIGHT_M, 0.06],
            });
          }
        }
      }
    }
  }
  const pallets: Placement[] = [];
  const loads: Placement[] = [];
  for (const slot of palletSlots()) {
    const [sx, , sz] = mapToScene(slot.x, slot.y);
    // The pallet's long side (model x) runs along the beams.
    const rotationY = slot.along === 'y' ? Math.PI / 2 : 0;
    pallets.push({ base: [sx, slot.levelM, sz], rotationY, size: PALLET_SIZE });
    if (slot.loadM > 0) {
      loads.push({
        base: [sx, slot.levelM + PALLET_SIZE[1], sz],
        rotationY,
        size: [1.12, slot.loadM, 0.94],
      });
    }
  }
  return { uprights, beams, pallets, loads };
}

/** Shelf board heights of the "Shelf Tall" model, scaled to SHELF_SIZE_M (measured in a render). */
const SHELF_BOARDS_M = [0.08, 0.83, 1.57, 2.31];

function shelfParts() {
  const units: Placement[] = [];
  const cartons: Placement[] = [];
  const random = seededRandom(23);
  for (const unit of SHELF_UNITS) {
    const [sx, , sz] = mapToScene(unit.x + SHELF_SIZE_M.width / 2, unit.y + SHELF_SIZE_M.depth / 2);
    units.push({
      base: [sx, 0, sz],
      size: [SHELF_SIZE_M.width, SHELF_SIZE_M.height, SHELF_SIZE_M.depth],
    });
    for (const board of SHELF_BOARDS_M) {
      for (const slot of [-0.62, 0, 0.62]) {
        if (random() < 0.3) {
          continue;
        }
        cartons.push({
          base: [sx + slot + (random() - 0.5) * 0.1, board + 0.03, sz],
          rotationY: (random() - 0.5) * 0.3,
          size: [0.5, 0.3 + random() * 0.18, 0.45],
        });
      }
    }
  }
  return { units, cartons };
}

function propParts() {
  const pallets: Placement[] = [];
  const stacks: Placement[] = [];
  const cones: Placement[] = [];
  for (const prop of PROPS) {
    const base = mapToScene(prop.x, prop.y);
    if (prop.kind === 'pallet-stack') {
      for (let level = 0; level < (prop.count ?? 1); level += 1) {
        pallets.push({
          base: [base[0], level * PALLET_SIZE[1], base[2]],
          rotationY: prop.yawRad + (level % 2) * 0.04,
          size: PALLET_SIZE,
        });
      }
    } else if (prop.kind === 'cartons') {
      stacks.push({ base, rotationY: prop.yawRad, scale: 0.75 });
    } else {
      cones.push({ base, rotationY: prop.yawRad, scale: 0.7 });
    }
  }
  return { pallets, stacks, cones };
}

/**
 * A wall panel facing INTO the hall: a single plane, so from outside (an orbited camera behind a
 * wall) it is back-face culled and the hall stays visible, like a cut-away model.
 */
function inwardPanel(
  wall: 'north' | 'east',
  from: number,
  to: number,
  yMin: number,
  yMax: number,
  inset = 0,
): Box {
  const along = (from + to) / 2;
  const centerY = (yMin + yMax) / 2;
  if (wall === 'north') {
    const [x, , z] = mapToScene(along, H - inset);
    // Plane normal +z (scene) = map south: into the hall.
    return { center: [x, centerY, z], size: [to - from, yMax - yMin, 1], rotationY: 0 };
  }
  const [x, , z] = mapToScene(W - inset, along);
  // Turned -90° about +y: normal -x, into the hall.
  return { center: [x, centerY, z], size: [to - from, yMax - yMin, 1], rotationY: -Math.PI / 2 };
}

function shellParts() {
  const t = WALL_THICKNESS_M;
  const walls: Box[] = [];
  const kick: Box[] = [];
  // North wall, cut by the loading doors, with a lintel above each door.
  const cuts = [...DOORS].sort((a, b) => a.xMin - b.xMin);
  let from = 0;
  for (const door of cuts) {
    walls.push(inwardPanel('north', from, door.xMin, 0, WALL_HEIGHT_M));
    walls.push(inwardPanel('north', door.xMin, door.xMax, DOOR_HEIGHT_M, WALL_HEIGHT_M));
    kick.push(inwardPanel('north', from, door.xMin, 0, 0.9, 0.01));
    from = door.xMax;
  }
  walls.push(inwardPanel('north', from, W, 0, WALL_HEIGHT_M));
  kick.push(inwardPanel('north', from, W, 0, 0.9, 0.01));
  // East wall, full height. South and west walls are low boxes, so they never hide a robot.
  walls.push(inwardPanel('east', 0, H, 0, WALL_HEIGHT_M));
  kick.push(inwardPanel('east', 0, H, 0, 0.9, 0.01));
  const lowWalls: Box[] = [
    rectBox({ xMin: -t, xMax: W + t, yMin: -t, yMax: 0 }, 0, LOW_WALL_HEIGHT_M),
    rectBox({ xMin: -t, xMax: 0, yMin: 0, yMax: H }, 0, LOW_WALL_HEIGHT_M),
  ];

  // Roller shutters, set back in the door openings, with horizontal slat lines.
  const shutters = DOORS.map((door) =>
    inwardPanel('north', door.xMin + 0.25, door.xMax - 0.25, 0, DOOR_HEIGHT_M - 0.3, -0.12),
  );
  const slats: Box[] = [];
  for (const door of DOORS) {
    for (let y = 0.35; y < DOOR_HEIGHT_M - 0.35; y += 0.35) {
      slats.push(inwardPanel('north', door.xMin + 0.25, door.xMax - 0.25, y, y + 0.03, -0.11));
    }
  }
  const frames: Placement[] = DOORS.map((door) => ({
    base: mapToScene((door.xMin + door.xMax) / 2, H + t / 2),
    // The model's width runs along its z: turn it to run along the wall (scene x).
    rotationY: Math.PI / 2,
    size: [0.4, DOOR_HEIGHT_M + 0.35, door.xMax - door.xMin + 0.5],
  }));

  // Roof trusses along the top of the tall walls and across the east storage, lamps under them.
  const trusses: Placement[] = [];
  const span = 6;
  for (let x = 0; x < W; x += span) {
    trusses.push({
      base: mapToScene(x + span / 2, H - 0.3, CEILING_HEIGHT_M - 1.2),
      rotationY: Math.PI / 2,
      size: [0.15, 1.2, span],
    });
  }
  for (let y = 0; y < H; y += span) {
    const length = Math.min(span, H - y);
    trusses.push({
      base: mapToScene(W - 0.3, y + length / 2, CEILING_HEIGHT_M - 1.2),
      size: [0.15, 1.2, length],
    });
  }
  for (const [, y] of LIGHTS.filter(([x]) => x > 30)) {
    trusses.push({
      base: mapToScene(35.8, y, CEILING_HEIGHT_M - 1.2),
      rotationY: Math.PI / 2,
      size: [0.15, 1.2, 8.4],
    });
  }
  const lamps: Placement[] = LIGHTS.map(([x, y]) => ({
    base: mapToScene(x, y, CEILING_HEIGHT_M - 1.2 - 0.85 * 1.6),
    scale: 1.6,
  }));

  return { walls, kick, lowWalls, shutters, slats, frames, trusses, lamps };
}

function markingParts() {
  const lanes = LANES.map((lane) => rectBox(laneRect(lane), 0.004, 0.009));
  const zones = DOORS.map(loadingZoneRect);
  const band = DOCK_ZONE_BAND_M;
  const z = DOCK_ZONE;
  const dockBand: Rect[] = [
    { xMin: z.xMin, xMax: z.xMax, yMin: z.yMax - band, yMax: z.yMax },
    { xMin: z.xMax - band, xMax: z.xMax, yMin: z.yMin, yMax: z.yMax - band },
  ];
  const chargers = WAREHOUSE.docks.map(([, y]) =>
    rectBox(
      {
        xMin: 0,
        xMax: CHARGER_DEPTH_M,
        yMin: y - CHARGER_WIDTH_M / 2,
        yMax: y + CHARGER_WIDTH_M / 2,
      },
      0,
      CHARGER_HEIGHT_M,
    ),
  );
  const chargerLights = WAREHOUSE.docks.map(([, y]) =>
    rectBox(
      { xMin: CHARGER_DEPTH_M, xMax: CHARGER_DEPTH_M + 0.01, yMin: y - 0.25, yMax: y + 0.25 },
      0.7,
      0.78,
    ),
  );
  return { lanes, hatched: [...zones, ...dockBand], chargers, chargerLights };
}

const RACKS = rackParts();
const SHELVES = shelfParts();
const PROP_PARTS = propParts();
const SHELL = shellParts();
const MARKINGS = markingParts();
const ALL_PALLETS = [...RACKS.pallets, ...PROP_PARTS.pallets];
const ALL_CARTONS = [...RACKS.loads, ...SHELVES.cartons];

function HatchedArea({ rect }: { rect: Rect }) {
  const width = rect.xMax - rect.xMin;
  const depth = rect.yMax - rect.yMin;
  const geometry = useMemo(() => hatchGeometry(width, depth), [width, depth]);
  const [cx, , cz] = mapToScene((rect.xMin + rect.xMax) / 2, (rect.yMin + rect.yMax) / 2, 0.005);
  return (
    <mesh geometry={geometry} position={[cx, 0.005, cz]} rotation-x={-Math.PI / 2} receiveShadow>
      <meshLambertMaterial map={hatchTexture()} transparent depthWrite={false} />
    </mesh>
  );
}

/** Everything that is not the floor, the route tape, the docks or a robot. */
export const WarehouseScenery = memo(function WarehouseScenery({
  colors,
  dark,
}: {
  colors: ThemeColors;
  dark: boolean;
}) {
  const wall = dark ? '#3f4a55' : '#d3d9de';
  const kick = dark ? '#262e36' : '#6b7782';
  return (
    <group>
      {/* Shell: walls, kick band, loading doors. */}
      <Boxes boxes={SHELL.walls} color={wall} panel />
      <Boxes boxes={SHELL.kick} color={kick} panel />
      <Boxes boxes={SHELL.lowWalls} color={wall} />
      <Boxes boxes={SHELL.shutters} color={dark ? '#56636f' : '#9aa7b2'} panel />
      <Boxes boxes={SHELL.slats} color={dark ? '#2f3840' : '#7a8794'} panel />
      <InstancedModel url={URLS.doorFrame} placements={SHELL.frames} />
      <InstancedModel url={URLS.truss} placements={SHELL.trusses} />
      <InstancedModel url={URLS.lamp} placements={SHELL.lamps} />
      {/* Floor markings. */}
      <Boxes boxes={MARKINGS.lanes} color={LANE_COLOR} />
      {MARKINGS.hatched.map((rect, index) => (
        <HatchedArea key={index} rect={rect} />
      ))}
      <Boxes boxes={MARKINGS.chargers} color={dark ? '#4b5661' : '#59636d'} castShadow />
      <Boxes boxes={MARKINGS.chargerLights} color={colors.ok} emissive />
      {/* Racking, pallets and loads. */}
      <Boxes boxes={RACKS.uprights} color={UPRIGHT_COLOR} castShadow />
      <Boxes boxes={RACKS.beams} color={BEAM_COLOR} />
      <InstancedModel url={URLS.pallet} placements={ALL_PALLETS} />
      <InstancedModel url={URLS.carton} placements={ALL_CARTONS} castShadow />
      <InstancedModel url={URLS.shelf} placements={SHELVES.units} castShadow />
      <InstancedModel url={URLS.cartonStack} placements={PROP_PARTS.stacks} castShadow />
      <InstancedModel url={URLS.cone} placements={PROP_PARTS.cones} />
    </group>
  );
});

// Start the downloads with the 3D chunk.
for (const url of Object.values(URLS)) {
  useGLTF.preload(url, false, false);
}
