import type { Mission, MissionTarget } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import { useDrivingReport, type DrivingReportStore } from '../control/drivingReport';
import { shortRobotId } from '../fleet/format';
import { DEFAULT_VIEWPORT as VIEWPORT, clampToFloor, worldToSvg } from './mapGeometry';

/** Decorative for screen readers: the mission panel and the mission list say the same in words. */

interface TargetMarkerProps {
  target: MissionTarget;
  /** The line starts at this robot. No line when its position is not known. */
  robot: RobotLiveState | undefined;
  /** While someone drives this robot. */
  drivenReport: DrivingReportStore | undefined;
  label: string;
  className: string;
}

function TargetMarker({ target, robot, drivenReport, label, className }: TargetMarkerProps) {
  const drivenPose = useDrivingReport(drivenReport, (report) => report.pose);
  const pose = drivenPose ?? robot?.pose ?? null;
  const end = worldToSvg(target.x_m, target.y_m, VIEWPORT);
  // Under the marker, where it does not hide the names A to E. Above it near the south wall.
  const labelY = target.y_m < 2 ? -20 : 30;
  let line = null;
  if (pose !== null) {
    const start = worldToSvg(...clampToFloor(pose.x_m, pose.y_m, VIEWPORT), VIEWPORT);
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
  robots: readonly RobotLiveState[];
  /** While someone drives the selected robot. */
  drivenReport: DrivingReportStore | undefined;
  /** Active missions only. */
  missions: readonly Mission[];
  selectedId: string | null;
  /** The point being chosen for the selected robot, not sent yet. */
  chosenTarget: MissionTarget | null;
}

export function MapTargets({
  robots,
  drivenReport,
  missions,
  selectedId,
  chosenTarget,
}: MapTargetsProps) {
  const robotOf = (robotId: string | null) => robots.find((robot) => robot.robot_id === robotId);
  return (
    <g aria-hidden="true">
      {missions.map((mission) => (
        <TargetMarker
          key={mission.mission_id}
          target={mission.target}
          robot={robotOf(mission.robot_id)}
          drivenReport={mission.robot_id === selectedId ? drivenReport : undefined}
          label={`${shortRobotId(mission.robot_id)} target`}
          className={mission.robot_id === selectedId ? 'target--selected' : ''}
        />
      ))}
      {chosenTarget !== null && (
        <TargetMarker
          target={chosenTarget}
          robot={robotOf(selectedId)}
          drivenReport={drivenReport}
          label="Not sent yet"
          className="target--selected target--chosen"
        />
      )}
    </g>
  );
}
