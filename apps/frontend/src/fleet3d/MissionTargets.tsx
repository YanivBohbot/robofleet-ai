import { useFrame, useThree } from '@react-three/fiber';
import { useEffect, useRef } from 'react';
import type { Mesh } from 'three';

import type { Mission, MissionTarget } from '../api/missions';
import type { DrawnPoses } from './frameOrder';
import { mapToScene, yawToSceneRotationY } from './sceneGeometry';
import { CHOSEN_TARGET, placeLabel, type LabelRegistry } from './SceneLabels';
import type { ThemeColors } from './themeColors';

const FLAT = -Math.PI / 2;
/** Above the dock tops (0.03 m), under the status disc of the robots (0.035 m). */
const LINE_Y_M = 0.032;
const MARK_Y_M = 0.034;
const LINE_WIDTH_M = 0.1;

interface TargetProps {
  /** Its label is registered under this id. */
  id: string;
  target: MissionTarget;
  robotId: string;
  color: string;
  labels: LabelRegistry;
  drawnPoses: DrawnPoses;
}

/** A ring and a dot at the target, and a line from the robot. No line without a robot to start at. */
function Target({ id, target, robotId, color, labels, drawnPoses }: TargetProps) {
  const line = useRef<Mesh>(null);
  const invalidate = useThree((state) => state.invalidate);
  const { x_m: x, y_m: y } = target;

  useEffect(() => {
    invalidate();
    return () => {
      invalidate();
    };
  }, [x, y, color, invalidate]);

  useFrame(({ camera, size }) => {
    placeLabel(labels.get(`target:${id}`), mapToScene(x, y - 0.9, MARK_Y_M), camera, size);
    const robot = drawnPoses.get(robotId);
    const strip = line.current;
    if (strip === null) {
      return;
    }
    strip.visible = robot !== undefined;
    if (robot !== undefined) {
      const dx = x - robot.xM;
      const dy = y - robot.yM;
      strip.position.set(...mapToScene(robot.xM + dx / 2, robot.yM + dy / 2, LINE_Y_M));
      strip.rotation.y = yawToSceneRotationY(Math.atan2(dy, dx));
      strip.scale.x = Math.max(Math.hypot(dx, dy), 0.001);
    }
  });

  return (
    <group>
      <mesh ref={line} visible={false}>
        <boxGeometry args={[1, 0.002, LINE_WIDTH_M]} />
        <meshBasicMaterial color={color} />
      </mesh>
      <mesh position={mapToScene(x, y, MARK_Y_M)} rotation-x={FLAT}>
        <ringGeometry args={[0.5, 0.65, 40]} />
        <meshBasicMaterial color={color} />
      </mesh>
      <mesh position={mapToScene(x, y, MARK_Y_M)} rotation-x={FLAT}>
        <circleGeometry args={[0.2, 24]} />
        <meshBasicMaterial color={color} />
      </mesh>
    </group>
  );
}

interface MissionTargetsProps {
  /** Active missions only. */
  missions: readonly Mission[];
  selectedId: string | null;
  /** The point being chosen for the selected robot, not sent yet. */
  chosenTarget: MissionTarget | null;
  colors: ThemeColors;
  labels: LabelRegistry;
  drawnPoses: DrawnPoses;
}

/** The same targets and colours as on the 2D map. */
export function MissionTargets({
  missions,
  selectedId,
  chosenTarget,
  colors,
  labels,
  drawnPoses,
}: MissionTargetsProps) {
  return (
    <>
      {missions.map((mission) => (
        <Target
          key={mission.mission_id}
          id={mission.mission_id}
          target={mission.target}
          robotId={mission.robot_id}
          color={mission.robot_id === selectedId ? colors.ink : colors.mark}
          labels={labels}
          drawnPoses={drawnPoses}
        />
      ))}
      {chosenTarget !== null && selectedId !== null && (
        <Target
          id={CHOSEN_TARGET}
          target={chosenTarget}
          robotId={selectedId}
          color={colors.accent}
          labels={labels}
          drawnPoses={drawnPoses}
        />
      )}
    </>
  );
}
