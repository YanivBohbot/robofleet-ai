import { memo, useCallback } from 'react';
import { Vector3, type Camera } from 'three';

import type { Mission, MissionTarget } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import { shortRobotId, statusTone } from '../fleet/format';
import { isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { DOCK_SIZE_M, WAREHOUSE } from '../floorMap/mapGeometry';
import { mapToScene, ndcToPixels, type Vec3 } from './sceneGeometry';

/**
 * Labels are plain DOM spans over the canvas, in this React tree, moved each rendered frame by
 * projecting their anchor (no extra React roots, no text drawn into WebGL).
 */

const W = WAREHOUSE.widthM;
const H = WAREHOUSE.heightM;

/** Label elements by key ("robot:<id>", "target:<mission id>" or a static tag key). */
export type LabelRegistry = Map<string, HTMLElement>;

/** The label key of the point that is chosen and not sent yet. */
export const CHOSEN_TARGET = 'chosen';

/** Floor annotations: dock names, waypoint letters and the map-frame axes. */
export const STATIC_TAGS: readonly { key: string; text: string; anchor: Vec3 }[] = [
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

const scratch = new Vector3();

/** Moves a label element to the screen position of a scene point. */
export function placeLabel(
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

interface SceneLabelsProps {
  labels: LabelRegistry;
  robots: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  missions: readonly Mission[];
  chosenTarget: MissionTarget | null;
}

/** Hidden until the first frame places them. Clicks go through to the robots. */
export const SceneLabels = memo(function SceneLabels({
  labels,
  robots,
  newestMs,
  selectedId,
  missions,
  chosenTarget,
}: SceneLabelsProps) {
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
  return (
    <div className="scene__labels" aria-hidden="true">
      {STATIC_TAGS.map((tag) => (
        <span key={tag.key} ref={registerLabel(tag.key)} className="scene__note">
          {tag.text}
        </span>
      ))}
      {missions.map((mission) => (
        <span
          key={mission.mission_id}
          ref={registerLabel(`target:${mission.mission_id}`)}
          className="scene__note scene__note--target"
        >
          {shortRobotId(mission.robot_id)} target
        </span>
      ))}
      {chosenTarget !== null && (
        <span
          ref={registerLabel(`target:${CHOSEN_TARGET}`)}
          className="scene__note scene__note--target"
        >
          Not sent yet
        </span>
      )}
      {robots.map((robot) => {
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
  );
});
