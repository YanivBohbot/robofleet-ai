import { OrbitControls } from '@react-three/drei';
import { useFrame, useThree } from '@react-three/fiber';
import { useLayoutEffect, useRef, type ComponentRef, type RefObject } from 'react';

import { WAREHOUSE } from '../floorMap/mapGeometry';
import { stepFollow, viewBehind, viewFromAbove, type FollowState } from './followCamera';
import { FRAME_ORDER, type DrawnPoses } from './frameOrder';
import { frameFloor, type Vec3 } from './sceneGeometry';

type OrbitControlsImpl = ComponentRef<typeof OrbitControls>;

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
      WAREHOUSE.widthM,
      WAREHOUSE.heightM,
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

interface FollowCameraProps {
  robotId: string;
  drawnPoses: DrawnPoses;
  controls: RefObject<OrbitControlsImpl | null>;
  reducedMotion: boolean;
}

/** In the scene only while the camera follows a robot. The geometry is in followCamera.ts. */
function FollowCamera({ robotId, drawnPoses, controls, reducedMotion }: FollowCameraProps) {
  const follow = useRef<FollowState | null>(null);
  const lookAt = useRef<Vec3 | null>(null);
  const invalidate = useThree((state) => state.invalidate);

  useLayoutEffect(() => {
    follow.current = null;
    invalidate();
    const orbit = controls.current;
    return () => {
      // The orbit controls go on from this view, instead of the one they had before.
      if (lookAt.current !== null) {
        orbit?.target.set(...lookAt.current);
      }
      invalidate();
    };
  }, [robotId, controls, reducedMotion, invalidate]);

  useFrame(({ camera }, deltaS) => {
    const robot = drawnPoses.get(robotId);
    if (robot === undefined) {
      return;
    }
    if (!reducedMotion) {
      follow.current = stepFollow(follow.current, robot, deltaS);
    }
    const view = follow.current === null ? viewFromAbove(robot) : viewBehind(robot, follow.current);
    camera.position.set(...view.position);
    camera.lookAt(...view.target);
    camera.updateMatrixWorld(); // The labels are placed in this same frame.
    lookAt.current = view.target;
    if (follow.current?.settled === false) {
      invalidate();
    }
  }, FRAME_ORDER.followCamera);
  return null;
}

interface SceneCameraProps {
  /** Null: the operator moves the camera. */
  followedId: string | null;
  drawnPoses: DrawnPoses;
  resetToken: number;
  reducedMotion: boolean;
  /** How close the operator can zoom, in metres. */
  minDistanceM: number;
}

export function SceneCamera({
  followedId,
  drawnPoses,
  resetToken,
  reducedMotion,
  minDistanceM,
}: SceneCameraProps) {
  const controls = useRef<OrbitControlsImpl>(null);
  return (
    <>
      <OrbitControls
        ref={controls}
        makeDefault
        enabled={followedId === null}
        enableDamping={!reducedMotion}
        // Never below the floor: the polar angle is measured from straight up.
        minPolarAngle={0}
        maxPolarAngle={Math.PI / 2 - 0.08}
        minDistance={minDistanceM}
        maxDistance={140}
        // Pan along the floor plane, so the orbit target stays on the floor.
        screenSpacePanning={false}
      />
      <FrameCamera controls={controls} resetToken={resetToken} />
      {followedId !== null && (
        <FollowCamera
          robotId={followedId}
          drawnPoses={drawnPoses}
          controls={controls}
          reducedMotion={reducedMotion}
        />
      )}
    </>
  );
}
