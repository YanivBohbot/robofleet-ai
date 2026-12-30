import { useFrame, useThree, type ThreeEvent } from '@react-three/fiber';
import { Suspense, useEffect, useRef } from 'react';
import type { Group } from 'three';

import type { RobotLiveState } from '../api/types';
import type { DrivingReportStore } from '../control/drivingReport';
import { statusTone } from '../fleet/format';
import { FRAME_ORDER, type DrawnPoses } from './frameOrder';
import { ModelBoundary } from './ModelBoundary';
import { planarPose, poseOnGlide, type ReportGlide } from './reportGlide';
import { RobotModel } from './RobotModel';
import { mapToScene, stepToward, yawToSceneRotationY, type Vec3 } from './sceneGeometry';
import { placeLabel, type LabelRegistry } from './SceneLabels';
import type { ThemeColors } from './themeColors';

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
/** Status disc under the robot: wider than the body (half-diagonal about 0.87 m), inside the
 * selection ring (inner radius 1.05 m). */
const STATUS_PAD_RADIUS_M = 0.98;
/* Floor decals of a robot, stacked above the dock tops (0.03 m) and the waypoint marks
 * (0.012 m) so a robot on a dock or a waypoint keeps them visible, with no z-fighting. */
const PAD_Y_M = 0.035;
const ARROW_Y_M = 0.04;
const RING_Y_M = 0.045;
const FLAT = -Math.PI / 2;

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
  robot: RobotLiveState;
  /** While someone drives this robot. */
  drivenReport: DrivingReportStore | undefined;
  stale: boolean;
  selected: boolean;
  colors: ThemeColors;
  reducedMotion: boolean;
  labels: LabelRegistry;
  drawnPoses: DrawnPoses;
  onSelect: (robotId: string) => void;
}

/** Its pose is never a prop of the group, so that a render cannot reset the glide. */
export function Robot({
  robot,
  drivenReport,
  stale,
  selected,
  colors,
  reducedMotion,
  labels,
  drawnPoses,
  onSelect,
}: RobotProps) {
  const robotId = robot.robot_id;
  const polled = robot.pose;
  const group = useRef<Group>(null);
  const reportGlide = useRef<ReportGlide | null>(null);
  const invalidate = useThree((state) => state.invalidate);
  const canvas = useThree((state) => state.gl.domElement);

  // A new pose from the poll, or the driving starts or ends: ask for a frame.
  const { x_m: x, y_m: y, yaw_rad: yaw } = polled ?? {};
  useEffect(() => {
    invalidate();
  }, [x, y, yaw, drivenReport, invalidate]);

  // 10 reports per second reach the scene without any React render. A robot that stands still
  // keeps the same pose object, and asks for no frame.
  useEffect(() => {
    let last = drivenReport?.get().pose;
    return drivenReport?.subscribe(() => {
      const { pose } = drivenReport.get();
      if (pose !== last) {
        last = pose;
        invalidate();
      }
    });
  }, [drivenReport, invalidate]);

  useEffect(
    () => () => {
      drawnPoses.delete(robotId);
    },
    [drawnPoses, robotId],
  );

  function nextStep(deltaS: number) {
    const drawn = drawnPoses.get(robotId) ?? null;
    const report = drivenReport?.get().pose ?? null;
    if (report === null) {
      reportGlide.current = null;
      return polled === null
        ? null
        : stepToward(drawn, planarPose(polled), deltaS, { reducedMotion });
    }
    if (reducedMotion || drawn === null) {
      return { pose: planarPose(report), settled: true };
    }
    const nowMs = performance.now();
    if (reportGlide.current?.report !== report) {
      // It started with the report, at most one frame ago.
      const startedMs = nowMs - Math.min(deltaS * 1000, 1000 / 60);
      reportGlide.current = { report, from: drawn, startedMs };
    }
    return poseOnGlide(reportGlide.current, nowMs);
  }

  useFrame((_state, deltaS) => {
    const node = group.current;
    const step = nextStep(deltaS);
    if (node === null || step === null) {
      return;
    }
    drawnPoses.set(robotId, step.pose);
    node.visible = true;
    node.position.set(...mapToScene(step.pose.xM, step.pose.yM));
    node.rotation.y = yawToSceneRotationY(step.pose.yawRad);
    if (!step.settled) {
      invalidate();
    }
  }, FRAME_ORDER.robots);

  useFrame(({ camera, size }) => {
    const drawn = drawnPoses.get(robotId);
    if (drawn !== undefined) {
      const anchor = mapToScene(drawn.xM, drawn.yM, LABEL_HEIGHT_M);
      placeLabel(labels.get(`robot:${robotId}`), anchor, camera, size);
    }
  });

  const color = colors[statusTone(robot.operational_status)];
  const surface = { transparent: true, opacity: stale ? STALE_OPACITY : 1, depthWrite: !stale };

  const primitive = <PrimitiveBody color={color} stale={stale} colors={colors} />;

  function onClick(event: ThreeEvent<MouseEvent>) {
    event.stopPropagation();
    onSelect(robotId);
  }

  return (
    <group ref={group} visible={false}>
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
