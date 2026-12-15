import { Grid, OrbitControls } from '@react-three/drei';
import { Canvas, useFrame, useThree, type ThreeEvent } from '@react-three/fiber';
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  Suspense,
  type ComponentRef,
  type RefObject,
} from 'react';
import { Object3D, Vector3, type Camera, type Group, type InstancedMesh } from 'three';

import type { RobotLiveState } from '../api/types';
import { shortRobotId, statusTone } from '../fleet/format';
import { isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { MapLegend } from '../fleet/MapLegend';
import { DOCK_SIZE_M, ROUTE_LOOP, WAREHOUSE } from '../fleet/mapGeometry';
import type { WarehouseMapProps } from '../fleet/WarehouseMap';
import {
  CAMERA_FOV_DEG,
  dashLoop,
  frameFloor,
  mapToScene,
  ndcToPixels,
  stepToward,
  yawToSceneRotationY,
  type PlanarPose,
  type Vec3,
} from './sceneGeometry';
import { ModelBoundary } from './ModelBoundary';
import { RobotModel } from './RobotModel';
import { WarehouseScenery, concreteTexture } from './WarehouseScenery';
import { readThemeColors, type ThemeColors } from './themeColors';
import { useMediaQuery } from './useMediaQuery';

/**
 * 3D view of the warehouse-1 floor (react-three-fiber). Loaded lazily by FloorView, so three.js
 * is not part of the initial bundle. It draws the same data as the 2D map: the floor, the docks,
 * the A-B-C-D loop and the robots, in the map frame transformed by sceneGeometry:
 * (x, y) -> (x, 0, -y), yaw -> rotation about +y.
 *
 * Rendering is on demand (`frameloop="demand"`): a frame is drawn only when the camera moves, a
 * new pose arrives or a robot is still gliding toward it. With every robot settled, nothing runs.
 *
 * Labels are plain DOM spans over the canvas, in this React tree, moved each rendered frame by
 * projecting their anchor (no extra React roots, no text drawn into WebGL).
 */

type OrbitControlsImpl = ComponentRef<typeof OrbitControls>;
type PlacedRobot = RobotLiveState & { pose: NonNullable<RobotLiveState['pose']> };
/** Label elements by key ("robot:<id>" or a static tag key), filled by ref callbacks. */
type LabelRegistry = Map<string, HTMLElement>;

const W = WAREHOUSE.widthM;
const H = WAREHOUSE.heightM;
const FLOOR_CENTRE = mapToScene(W / 2, H / 2);
/** First guess before the canvas is measured; FrameCamera reframes with the real aspect. */
const INITIAL_CAMERA = {
  fov: CAMERA_FOV_DEG,
  near: 0.5,
  far: 600,
  position: [...frameFloor(W, H, 1.8).position] as [number, number, number],
};
const SHADOW_MAP_SIZE: [number, number] = [2048, 2048];
const LIGHT_POSITION: Vec3 = [FLOOR_CENTRE[0] - 14, 40, FLOOR_CENTRE[2] + 24];
const TAPE_DASHES = dashLoop(
  ROUTE_LOOP.map((name) => WAREHOUSE.waypoints[name]),
  1,
  0.6,
);

/** Floor annotations: dock names, waypoint letters and the map-frame axes. */
const STATIC_TAGS: readonly { key: string; text: string; anchor: Vec3 }[] = [
  ...WAREHOUSE.docks.map(([x, y], index) => ({
    key: `dock${String(index)}`,
    text: `Dock ${String(index + 1)}`,
    anchor: mapToScene(x - DOCK_SIZE_M / 2 - 1.6, y, 0.1),
  })),
  ...Object.entries(WAREHOUSE.waypoints).map(([name, [x, y]]) => ({
    key: `wp${name}`,
    text: name,
    anchor: mapToScene(x + 0.9, y + 0.9, 0.1),
  })),
  { key: 'origin', text: '0', anchor: mapToScene(-0.8, -0.8) },
  { key: 'x', text: 'x east', anchor: mapToScene(W - 2, -1.4) },
  { key: 'y', text: 'y north', anchor: mapToScene(0, H + 1.2) },
];

/* Primitive AMR (fallback body), in metres, drawn about 1.3x a real compact AMR so it reads at
 * fleet scale. The glTF body (RobotModel) is fitted to the same 1.3 m length.
 * Local frame: +x is the robot's forward (its yaw), +y up. */
const CHASSIS: Vec3 = [1.15, 0.3, 0.78];
const CHASSIS_Y = 0.3;
const DECK: Vec3 = [0.72, 0.05, 0.6];
const WHEEL_RADIUS = 0.15;
const WHEEL_POSITIONS: Vec3[] = [
  [0.36, WHEEL_RADIUS, 0.42],
  [0.36, WHEEL_RADIUS, -0.42],
  [-0.36, WHEEL_RADIUS, 0.42],
  [-0.36, WHEEL_RADIUS, -0.42],
];
const LABEL_HEIGHT_M = 1.7;
/** Click target: one low-poly cylinder per robot (cheap to raycast), taller than the robot so a
 * click just under the floating label still lands on it. */
const HIT_RADIUS_M = 0.95;
const HIT_HEIGHT_M = 1.6;
const STALE_OPACITY = 0.28;
/** Fog distances from the camera (the opening view is about 45-60 m from the floor). */
const FOG_NEAR_M = 55;
const FOG_FAR_M = 170;
/** Status disc under the robot: wider than the body (half-diagonal about 0.87 m), inside the
 * selection ring (inner radius 1.05 m). */
const STATUS_PAD_RADIUS_M = 0.98;
/* Floor decals of a robot, stacked above the dock tops (0.03 m) and the waypoint marks
 * (0.012 m) so a robot on a dock or a waypoint keeps them visible, with no z-fighting. */
const PAD_Y_M = 0.035;
const ARROW_Y_M = 0.04;
const RING_Y_M = 0.045;
const FLAT = -Math.PI / 2;

const scratch = new Vector3();

/** Moves a label element to the screen position of a scene point. */
function placeLabel(
  element: HTMLElement | undefined,
  anchor: Vec3,
  camera: Camera,
  size: { width: number; height: number },
) {
  if (element === undefined) {
    return;
  }
  scratch.set(...anchor).project(camera);
  const { x, y, visible } = ndcToPixels([scratch.x, scratch.y, scratch.z], size.width, size.height);
  element.style.transform = `translate(${x.toFixed(1)}px, ${y.toFixed(1)}px) translate(-50%, -50%)`;
  element.style.visibility = visible ? 'visible' : 'hidden';
}

/** Soft indoor light: a cool sky / warm floor bounce, plus one warm key light with shadows. */
function Lights({ dark }: { dark: boolean }) {
  const [target] = useState(() => new Object3D());
  return (
    <>
      <hemisphereLight args={['#f3f6ff', '#c2b9a8', dark ? 1.5 : 1.8]} />
      <primitive object={target} position={FLOOR_CENTRE} />
      <directionalLight
        target={target}
        position={LIGHT_POSITION}
        color="#fff4e2"
        intensity={dark ? 1.2 : 1.5}
        castShadow
        shadow-mapSize={SHADOW_MAP_SIZE}
        shadow-bias={-0.0004}
        shadow-normalBias={0.03}
        shadow-radius={4}
        shadow-camera-left={-30}
        shadow-camera-right={30}
        shadow-camera-top={24}
        shadow-camera-bottom={-24}
        shadow-camera-near={5}
        shadow-camera-far={110}
      />
    </>
  );
}

function FloorTape({ color }: { color: string }) {
  const mesh = useRef<InstancedMesh>(null);
  useLayoutEffect(() => {
    const instances = mesh.current;
    if (instances === null) {
      return;
    }
    const dummy = new Object3D();
    TAPE_DASHES.forEach((dash, index) => {
      dummy.position.set(...mapToScene(dash.xM, dash.yM, 0.006));
      dummy.rotation.set(0, yawToSceneRotationY(dash.yawRad), 0);
      dummy.scale.set(dash.lengthM, 1, 1);
      dummy.updateMatrix();
      instances.setMatrixAt(index, dummy.matrix);
    });
    instances.instanceMatrix.needsUpdate = true;
    instances.computeBoundingSphere();
  }, []);
  return (
    <instancedMesh ref={mesh} args={[undefined, undefined, TAPE_DASHES.length]} receiveShadow>
      <boxGeometry args={[1, 0.012, 0.16]} />
      <meshLambertMaterial color={color} />
    </instancedMesh>
  );
}

function Floor({ colors, labels }: { colors: ThemeColors; labels: LabelRegistry }) {
  useFrame(({ camera, size }) => {
    for (const tag of STATIC_TAGS) {
      placeLabel(labels.get(tag.key), tag.anchor, camera, size);
    }
  });
  return (
    <group>
      <mesh rotation-x={FLAT} position={FLOOR_CENTRE} receiveShadow>
        <planeGeometry args={[W, H]} />
        {/* Concrete: a generated mottling texture multiplied with the theme's floor colour. */}
        <meshLambertMaterial color={colors.floor} map={concreteTexture()} />
      </mesh>
      <Grid
        args={[W, H]}
        position={[FLOOR_CENTRE[0], 0.003, FLOOR_CENTRE[2]]}
        cellSize={1}
        sectionSize={5}
        cellThickness={0.7}
        sectionThickness={1.2}
        cellColor={colors.grid}
        sectionColor={colors.gridMajor}
        fadeDistance={1000}
        fadeStrength={0}
      />
      <FloorTape color={colors.tape} />
      {WAREHOUSE.docks.map(([x, y], index) => (
        <mesh key={`dock${String(index)}`} position={mapToScene(x, y, 0.015)} receiveShadow>
          <boxGeometry args={[DOCK_SIZE_M, 0.03, DOCK_SIZE_M]} />
          <meshLambertMaterial color={colors.mark} />
        </mesh>
      ))}
      {Object.entries(WAREHOUSE.waypoints).map(([name, [x, y]]) => (
        <mesh key={name} rotation-x={FLAT} position={mapToScene(x, y, 0.012)}>
          <circleGeometry args={[0.42, 4]} />
          <meshBasicMaterial color={colors.mark} />
        </mesh>
      ))}
    </group>
  );
}

interface PrimitiveBodyProps {
  color: string;
  stale: boolean;
  colors: ThemeColors;
}

/** The stylised robot drawn from primitives: the fallback while the glTF model loads or if it
 * fails. Chassis in the status tone, nose wedge pointing along +x (the heading). */
function PrimitiveBody({ color, stale, colors }: PrimitiveBodyProps) {
  const surface = { transparent: true, opacity: stale ? STALE_OPACITY : 1, depthWrite: !stale };
  return (
    <group>
      {/* Chassis, deck and lidar puck. */}
      <mesh position={[0, CHASSIS_Y, 0]} castShadow={!stale}>
        <boxGeometry args={CHASSIS} />
        <meshStandardMaterial color={color} roughness={0.6} {...surface} />
      </mesh>
      <mesh position={[-0.08, CHASSIS_Y + CHASSIS[1] / 2 + DECK[1] / 2, 0]} castShadow={!stale}>
        <boxGeometry args={DECK} />
        <meshStandardMaterial color={colors.floor} roughness={0.9} {...surface} />
      </mesh>
      <mesh position={[0.34, CHASSIS_Y + CHASSIS[1] / 2 + 0.09, 0]} castShadow={!stale}>
        <cylinderGeometry args={[0.12, 0.12, 0.13, 20]} />
        <meshStandardMaterial color={colors.ink} roughness={0.5} {...surface} />
      </mesh>
      {/* Nose: a wedge on the front face, pointing along +x (the heading). */}
      <mesh
        position={[CHASSIS[0] / 2 + 0.14, CHASSIS_Y, 0]}
        rotation-z={-Math.PI / 2}
        castShadow={!stale}
      >
        <coneGeometry args={[0.22, 0.3, 4]} />
        <meshStandardMaterial color={colors.ink} roughness={0.5} {...surface} />
      </mesh>
      {WHEEL_POSITIONS.map((position, index) => (
        <mesh key={index} position={position} rotation-x={Math.PI / 2}>
          <cylinderGeometry args={[WHEEL_RADIUS, WHEEL_RADIUS, 0.1, 16]} />
          <meshStandardMaterial color={colors.inkMuted} roughness={0.9} {...surface} />
        </mesh>
      ))}
    </group>
  );
}

interface RobotProps {
  robot: PlacedRobot;
  stale: boolean;
  selected: boolean;
  colors: ThemeColors;
  reducedMotion: boolean;
  labels: LabelRegistry;
  onSelect: (robotId: string) => void;
}

function Robot({ robot, stale, selected, colors, reducedMotion, labels, onSelect }: RobotProps) {
  const group = useRef<Group>(null);
  /** Pose drawn last frame (null before the first frame). */
  const drawn = useRef<PlanarPose | null>(null);
  const { x_m: x, y_m: y, yaw_rad: yaw } = robot.pose;
  const target = useRef<PlanarPose>({ xM: x, yM: y, yawRad: yaw });
  const invalidate = useThree((state) => state.invalidate);
  const canvas = useThree((state) => state.gl.domElement);

  // A new pose from the poll: retarget the glide and ask for a frame. The group is never given a
  // declarative position, so a re-render cannot reset the glide.
  useEffect(() => {
    target.current = { xM: x, yM: y, yawRad: yaw };
    invalidate();
  }, [x, y, yaw, invalidate]);

  useFrame((state, delta) => {
    const node = group.current;
    if (node === null) {
      return;
    }
    const step = stepToward(drawn.current, target.current, delta, { reducedMotion });
    drawn.current = step.pose;
    node.position.set(...mapToScene(step.pose.xM, step.pose.yM));
    node.rotation.y = yawToSceneRotationY(step.pose.yawRad);
    placeLabel(
      labels.get(`robot:${robot.robot_id}`),
      mapToScene(step.pose.xM, step.pose.yM, LABEL_HEIGHT_M),
      state.camera,
      state.size,
    );
    if (!step.settled) {
      state.invalidate();
    }
  });

  const color = colors[statusTone(robot.operational_status)];
  const surface = { transparent: true, opacity: stale ? STALE_OPACITY : 1, depthWrite: !stale };

  const primitive = <PrimitiveBody color={color} stale={stale} colors={colors} />;

  function onClick(event: ThreeEvent<MouseEvent>) {
    event.stopPropagation();
    onSelect(robot.robot_id);
  }

  return (
    <group ref={group}>
      {/* Status pad: a disc in the status tone under the robot. The glTF body keeps its own
          colours, so the pad (with the heading arrow and the label) carries the status. */}
      <mesh position={[0, PAD_Y_M, 0]} rotation-x={FLAT}>
        <circleGeometry args={[STATUS_PAD_RADIUS_M, 40]} />
        <meshBasicMaterial color={color} {...surface} />
      </mesh>
      {/* glTF body; the primitive robot while it loads and if it cannot be loaded. */}
      <ModelBoundary fallback={primitive}>
        <Suspense fallback={primitive}>
          <RobotModel stale={stale} staleOpacity={STALE_OPACITY} />
        </Suspense>
      </ModelBoundary>
      {/* Heading arrow on the floor, like the 2D map's. */}
      <mesh position={[CHASSIS[0] / 2 + 0.75, ARROW_Y_M, 0]} rotation-x={FLAT}>
        <circleGeometry args={[0.28, 3]} />
        <meshBasicMaterial color={color} {...surface} />
      </mesh>
      {/* Selection ring. */}
      <mesh position={[0, RING_Y_M, 0]} rotation-x={FLAT} visible={selected}>
        <ringGeometry args={[1.05, 1.25, 48]} />
        <meshBasicMaterial color={colors.ink} />
      </mesh>
      <mesh
        position={[0, HIT_HEIGHT_M / 2, 0]}
        onClick={onClick}
        onPointerOver={(event) => {
          event.stopPropagation();
          canvas.style.cursor = 'pointer';
        }}
        onPointerOut={() => {
          canvas.style.cursor = '';
        }}
      >
        <cylinderGeometry args={[HIT_RADIUS_M, HIT_RADIUS_M, HIT_HEIGHT_M, 10]} />
        {/* Not drawn, but still raycast: the mesh stays visible, only its material is not. */}
        <meshBasicMaterial visible={false} />
      </mesh>
    </group>
  );
}

/** Room around the floor when framing (frameFloor's default is 1.08). */
const FRAME_MARGIN = 1.16;

/** Frames the whole floor on mount and on "Reset view". Resizing keeps the user's view. */
function FrameCamera({
  controls,
  resetToken,
}: {
  controls: RefObject<OrbitControlsImpl | null>;
  resetToken: number;
}) {
  const camera = useThree((state) => state.camera);
  const get = useThree((state) => state.get);
  const invalidate = useThree((state) => state.invalidate);
  useLayoutEffect(() => {
    const { width, height } = get().size;
    // A wider margin than the default keeps the dock labels west of the floor inside the canvas.
    const framing = frameFloor(
      W,
      H,
      height > 0 ? width / height : 1.8,
      undefined,
      undefined,
      FRAME_MARGIN,
    );
    camera.position.set(...framing.position);
    const orbit = controls.current;
    if (orbit === null) {
      camera.lookAt(...framing.target);
    } else {
      orbit.target.set(...framing.target);
      orbit.update();
    }
    invalidate();
  }, [camera, controls, get, invalidate, resetToken]);
  return null;
}

interface SceneProps {
  placed: readonly PlacedRobot[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  colors: ThemeColors;
  reducedMotion: boolean;
  resetToken: number;
  labels: LabelRegistry;
  dark: boolean;
}

const Scene = memo(function Scene({
  placed,
  newestMs,
  selectedId,
  onSelect,
  colors,
  reducedMotion,
  resetToken,
  labels,
  dark,
}: SceneProps) {
  const controls = useRef<OrbitControlsImpl>(null);
  return (
    <>
      <color attach="background" args={[colors.background]} />
      {/* Subtle depth: only the far end of the hall fades toward the background colour. */}
      <fog attach="fog" args={[colors.background, FOG_NEAR_M, FOG_FAR_M]} />
      <Lights dark={dark} />
      <Floor colors={colors} labels={labels} />
      <WarehouseScenery colors={colors} dark={dark} />
      {placed.map((robot) => (
        <Robot
          key={robot.robot_id}
          robot={robot}
          stale={isPossiblyStale(lagSeconds(robot, newestMs))}
          selected={robot.robot_id === selectedId}
          colors={colors}
          reducedMotion={reducedMotion}
          labels={labels}
          onSelect={onSelect}
        />
      ))}
      <OrbitControls
        ref={controls}
        makeDefault
        enableDamping={!reducedMotion}
        // Never below the floor: the polar angle is measured from straight up.
        minPolarAngle={0}
        maxPolarAngle={Math.PI / 2 - 0.08}
        minDistance={6}
        maxDistance={140}
        // Pan along the floor plane, so the orbit target stays on the floor.
        screenSpacePanning={false}
      />
      <FrameCamera controls={controls} resetToken={resetToken} />
    </>
  );
});

function Warehouse3D({ items, newestMs, selectedId, onSelect }: WarehouseMapProps) {
  const host = useRef<HTMLDivElement>(null);
  const dark = useMediaQuery('(prefers-color-scheme: dark)');
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const [colors, setColors] = useState<ThemeColors | null>(null);
  const [resetToken, setResetToken] = useState(0);
  const [labels] = useState<LabelRegistry>(() => new Map());

  // Resolve the CSS tokens for the current theme (again whenever the scheme flips).
  useLayoutEffect(() => {
    if (host.current !== null) {
      setColors(readThemeColors(host.current));
    }
  }, [dark]);

  const registerLabel = useCallback(
    (key: string) => (element: HTMLElement | null) => {
      if (element === null) {
        labels.delete(key);
      } else {
        labels.set(key, element);
      }
    },
    [labels],
  );

  const placed = items.filter((robot): robot is PlacedRobot => robot.pose !== null);
  const unplaced = items.length - placed.length;

  return (
    <figure className="map">
      <div className="scene-frame">
        <div
          ref={host}
          className="scene"
          role="img"
          aria-label="3D view of the warehouse floor. Visual only: the fleet table lists every robot and selects one from the keyboard."
          data-testid="warehouse-3d"
        >
          {colors !== null && (
            <Canvas
              frameloop="demand"
              flat
              shadows="percentage"
              dpr={[1, 2]}
              camera={INITIAL_CAMERA}
              fallback={
                <p className="notice">
                  The 3D view needs WebGL, which this browser does not provide.
                </p>
              }
            >
              <Scene
                placed={placed}
                newestMs={newestMs}
                selectedId={selectedId}
                onSelect={onSelect}
                colors={colors}
                reducedMotion={reducedMotion}
                resetToken={resetToken}
                labels={labels}
                dark={dark}
              />
            </Canvas>
          )}
          {/* Hidden until the first frame places them. Clicks go through to the robots. */}
          <div className="scene__labels" aria-hidden="true">
            {STATIC_TAGS.map((tag) => (
              <span key={tag.key} ref={registerLabel(tag.key)} className="scene__note">
                {tag.text}
              </span>
            ))}
            {placed.map((robot) => {
              const tone = statusTone(robot.operational_status);
              const classes = ['scene__tag', `scene__tag--${tone}`];
              if (robot.robot_id === selectedId) classes.push('is-selected');
              if (isPossiblyStale(lagSeconds(robot, newestMs))) classes.push('is-stale');
              return (
                <span
                  key={robot.robot_id}
                  ref={registerLabel(`robot:${robot.robot_id}`)}
                  className={classes.join(' ')}
                  data-robot-label={robot.robot_id}
                >
                  {shortRobotId(robot.robot_id)}
                </span>
              );
            })}
          </div>
        </div>
        <button
          type="button"
          className="button scene__reset"
          onClick={() => {
            setResetToken((token) => token + 1);
          }}
        >
          Reset view
        </button>
      </div>
      <MapLegend
        staleLabel="Translucent: possibly stale"
        hint="Grid 1 m, north at the top. Drag to orbit, right-drag to pan, scroll to zoom. Robots are drawn larger than life; the table has the exact poses. Racks, walls and props are decoration: the simulated robots do not see them."
        unplaced={unplaced}
      />
    </figure>
  );
}

export default memo(Warehouse3D);
