import type { Mission, MissionTarget } from '../api/missions';
import { shortRobotId } from './format';
import { DEFAULT_VIEWPORT as VIEWPORT, clampToFloor, worldToSvg } from './mapGeometry';
import type { PlacedRobot } from './RobotMarker';

/** Decorative for screen readers: the mission panel and the mission list say the same in words. */

interface TargetMarkerProps {
  target: MissionTarget;
  /** The line starts at this robot. No line when its position is not known. */
  robot: PlacedRobot | undefined;
  label: string;
  className: string;
}

function TargetMarker({ target, robot, label, className }: TargetMarkerProps) {
  const end = worldToSvg(target.x_m, target.y_m, VIEWPORT);
  // Under the marker, where it does not hide the names A to E. Above it near the south wall.
  const labelY = target.y_m < 2 ? -20 : 30;
  let line = null;
  if (robot !== undefined) {
    const start = worldToSvg(...clampToFloor(robot.pose.x_m, robot.pose.y_m, VIEWPORT), VIEWPORT);
    line = <line x1={start.x} y1={start.y} x2={end.x} y2={end.y} className="target__line" />;
  }
  return (
    <g className={`target ${className}`}>
      {line}
      <g transform={`translate(${String(end.x)} ${String(end.y)})`}>
        <circle r={13} className="target__ring" />
        <circle r={4} className="target__dot" />
        <text y={labelY} className="target__label">
          {label}
        </text>
      </g>
    </g>
  );
}

interface MapTargetsProps {
  robots: readonly PlacedRobot[];
  /** Active missions only. */
  missions: readonly Mission[];
  selectedId: string | null;
  /** The point being chosen for the selected robot, not sent yet. */
  chosenTarget: MissionTarget | null;
}

export function MapTargets({ robots, missions, selectedId, chosenTarget }: MapTargetsProps) {
  const robotOf = (robotId: string | null) => robots.find((robot) => robot.robot_id === robotId);
  return (
    <g aria-hidden="true">
      {missions.map((mission) => (
        <TargetMarker
          key={mission.mission_id}
          target={mission.target}
          robot={robotOf(mission.robot_id)}
          label={`${shortRobotId(mission.robot_id)} target`}
          className={mission.robot_id === selectedId ? 'target--selected' : ''}
        />
      ))}
      {chosenTarget !== null && (
        <TargetMarker
          target={chosenTarget}
          robot={robotOf(selectedId)}
          label="Not sent yet"
          className="target--selected target--chosen"
        />
      )}
    </g>
  );
}
