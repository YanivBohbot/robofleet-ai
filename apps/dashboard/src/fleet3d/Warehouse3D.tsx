import { Canvas, useThree } from '@react-three/fiber';
import { memo, useEffect, useLayoutEffect, useRef, useState } from 'react';

import type { Mission, MissionTarget } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import type { DrivingReportStore } from '../control/drivingReport';
import { robotName } from '../fleet/format';
import { isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { MapLegend } from '../floorMap/MapLegend';
import { WAREHOUSE } from '../floorMap/mapGeometry';
import type { WarehouseMapProps } from '../floorMap/WarehouseMap';
import type { DrawnPoses } from './frameOrder';
import { MissionTargets } from './MissionTargets';
import { Robot } from './Robot3D';
import { SceneCamera } from './SceneCamera';
import { CAMERA_FOV_DEG, frameFloor } from './sceneGeometry';
import { SceneLabels, type LabelRegistry } from './SceneLabels';
import { readThemeColors, type ThemeColors } from './themeColors';
import { useFollowedRobot } from './useFollowedRobot';
import { useMediaQuery } from './useMediaQuery';
import { Floor, Lights } from './WarehouseFloor';
import { WarehouseScenery } from './WarehouseScenery';

/**
 * 3D view of the warehouse-1 floor (react-three-fiber). Loaded lazily by FloorView, so three.js
 * is not part of the initial bundle. It draws the same data as the 2D map: the floor, the docks,
 * the A-B-C-D loop and the robots, in the map frame transformed by sceneGeometry:
 * (x, y) -> (x, 0, -y), yaw -> rotation about +y.
 *
 * Rendering is on demand (`frameloop="demand"`): a frame is drawn only when the camera moves, a
 * new pose arrives or a robot is still gliding toward it. With every robot settled, nothing runs.
 */

/** First guess before the canvas is measured; FrameCamera reframes with the real aspect. */
const INITIAL_CAMERA = {
  fov: CAMERA_FOV_DEG,
  near: 0.5,
  far: 600,
  position: [...frameFloor(WAREHOUSE.widthM, WAREHOUSE.heightM, 1.8).position] as [
    number,
    number,
    number,
  ],
};
/** Fog distances from the camera (the opening view is about 45-60 m from the floor). */
const FOG_NEAR_M = 55;
const FOG_FAR_M = 170;
const MIN_DISTANCE_M = 6;
/** The view that the follow camera leaves can be this close. */
const MIN_DISTANCE_AFTER_FOLLOW_M = 4;

const ORBIT_HINT = 'Drag to orbit, right-drag to pan, scroll to zoom.';
const DECORATION_HINT =
  'Robots are drawn larger than life; the table has the exact poses. Racks, walls and props are decoration: the simulated robots do not see them.';

export interface Warehouse3DProps extends WarehouseMapProps {
  /** Offers the follow camera, in the Operations view. */
  canFollow?: boolean;
  /** The browser took the graphics context back: the picture is frozen. */
  onContextLost?: (() => void) | undefined;
}

interface SceneProps {
  robots: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  drivenReport: DrivingReportStore | undefined;
  missions: readonly Mission[];
  chosenTarget: MissionTarget | null;
  followedId: string | null;
  canFollow: boolean;
  onContextLost: (() => void) | undefined;
  colors: ThemeColors;
  reducedMotion: boolean;
  resetToken: number;
  labels: LabelRegistry;
  dark: boolean;
}

function Scene({
  robots,
  newestMs,
  selectedId,
  onSelect,
  drivenReport,
  missions,
  chosenTarget,
  followedId,
  canFollow,
  onContextLost,
  colors,
  reducedMotion,
  resetToken,
  labels,
  dark,
}: SceneProps) {
  const [drawnPoses] = useState<DrawnPoses>(() => new Map());
  return (
    <>
      <color attach="background" args={[colors.background]} />
      {/* Subtle depth: only the far end of the hall fades toward the background colour. */}
      <fog attach="fog" args={[colors.background, FOG_NEAR_M, FOG_FAR_M]} />
      <Lights dark={dark} />
      <Floor colors={colors} labels={labels} />
      <WarehouseScenery colors={colors} dark={dark} />
      <MissionTargets
        missions={missions}
        selectedId={selectedId}
        chosenTarget={chosenTarget}
        colors={colors}
        labels={labels}
        drawnPoses={drawnPoses}
      />
      {robots.map((robot) => (
        <Robot
          key={robot.robot_id}
          robot={robot}
          drivenReport={robot.robot_id === selectedId ? drivenReport : undefined}
          stale={isPossiblyStale(lagSeconds(robot, newestMs))}
          selected={robot.robot_id === selectedId}
          colors={colors}
          reducedMotion={reducedMotion}
          labels={labels}
          drawnPoses={drawnPoses}
          onSelect={onSelect}
        />
      ))}
      <SceneCamera
        followedId={followedId}
        drawnPoses={drawnPoses}
        resetToken={resetToken}
        reducedMotion={reducedMotion}
        minDistanceM={canFollow ? MIN_DISTANCE_AFTER_FOLLOW_M : MIN_DISTANCE_M}
      />
      {onContextLost !== undefined && <ContextLoss onLost={onContextLost} />}
    </>
  );
}

/** react-three-fiber loses the context on purpose after an unmount: no listener is left then. */
function ContextLoss({ onLost }: { onLost: () => void }) {
  const canvas = useThree((state) => state.gl.domElement);
  useEffect(() => {
    canvas.addEventListener('webglcontextlost', onLost);
    return () => {
      canvas.removeEventListener('webglcontextlost', onLost);
    };
  }, [canvas, onLost]);
  return null;
}

const NO_MISSIONS: readonly Mission[] = [];

function Warehouse3D({
  items,
  newestMs,
  selectedId,
  onSelect,
  drivenReport,
  missions = NO_MISSIONS,
  chosenTarget = null,
  canFollow = false,
  onContextLost,
}: Warehouse3DProps) {
  const host = useRef<HTMLDivElement>(null);
  const dark = useMediaQuery('(prefers-color-scheme: dark)');
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const [colors, setColors] = useState<ThemeColors | null>(null);
  const [resetToken, setResetToken] = useState(0);
  const [labels] = useState<LabelRegistry>(() => new Map());
  const [followedId, setFollowedId] = useFollowedRobot(selectedId, drivenReport !== undefined);

  // Resolve the CSS tokens for the current theme (again whenever the scheme flips).
  useLayoutEffect(() => {
    if (host.current !== null) {
      setColors(readThemeColors(host.current));
    }
  }, [dark]);

  // The driven robot has its own reports, even if it never sent telemetry.
  const placed = items.filter(
    (robot) => robot.pose !== null || (drivenReport !== undefined && robot.robot_id === selectedId),
  );
  const cameraHint =
    followedId === null
      ? // The view that the follow camera leaves can look any way.
        `Grid 1 m, north at the top${canFollow ? ' after a reset' : ''}. ${ORBIT_HINT}`
      : reducedMotion
        ? `Grid 1 m. The camera follows ${robotName(followedId)} from above, north at the top.`
        : `Grid 1 m. The camera follows ${robotName(followedId)}: forward is up.`;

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
                robots={placed}
                newestMs={newestMs}
                selectedId={selectedId}
                onSelect={onSelect}
                drivenReport={drivenReport}
                missions={missions}
                chosenTarget={chosenTarget}
                followedId={followedId}
                canFollow={canFollow}
                onContextLost={onContextLost}
                colors={colors}
                reducedMotion={reducedMotion}
                resetToken={resetToken}
                labels={labels}
                dark={dark}
              />
            </Canvas>
          )}
          <SceneLabels
            labels={labels}
            robots={placed}
            newestMs={newestMs}
            selectedId={selectedId}
            missions={missions}
            chosenTarget={chosenTarget}
          />
        </div>
        <div className="scene__buttons">
          {canFollow && selectedId !== null && (
            <button
              type="button"
              className="button scene__follow"
              aria-pressed={followedId !== null}
              onClick={() => {
                setFollowedId(followedId === null ? selectedId : null);
              }}
            >
              Follow {robotName(selectedId)}
            </button>
          )}
          <button
            type="button"
            className="button scene__reset"
            onClick={() => {
              setFollowedId(null);
              setResetToken((token) => token + 1);
            }}
          >
            Reset view
          </button>
        </div>
      </div>
      <MapLegend
        staleLabel="Translucent: possibly stale"
        hint={`${cameraHint} ${DECORATION_HINT}`}
        unplaced={items.length - placed.length}
      />
    </figure>
  );
}

export default memo(Warehouse3D);
