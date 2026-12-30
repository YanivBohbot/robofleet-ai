import type { KeyboardEvent } from 'react';

import type { RobotLiveState } from '../api/types';
import { useDrivingReport, type DrivingReportStore } from '../control/drivingReport';
import { formatPercent, shortRobotId, statusLabel, statusTone } from '../fleet/format';
import {
  DEFAULT_VIEWPORT as VIEWPORT,
  clampToFloor,
  headingTip,
  isInsideFloor,
  svgRotationDeg,
  worldToSvg,
} from './mapGeometry';

/** In SVG units, 20 per metre: 0.85 m, larger than the real robot, so that it is easy to see. */
const ROBOT_RADIUS = 17;
const HEADING_LENGTH_M = 1.25;

interface RobotMarkerProps {
  robot: RobotLiveState;
  /** While someone drives this robot. */
  drivenReport: DrivingReportStore | undefined;
  stale: boolean;
  selected: boolean;
  onSelect: (robotId: string) => void;
}

/** Draws nothing for a robot without a position. */
export function RobotMarker({ robot, drivenReport, stale, selected, onSelect }: RobotMarkerProps) {
  // The polled position can be 1.5 s old, which is too late to drive with.
  const drivenPose = useDrivingReport(drivenReport, (report) => report.pose);
  const pose = drivenPose ?? robot.pose;
  if (pose === null) {
    return null;
  }
  const [x, y] = clampToFloor(pose.x_m, pose.y_m, VIEWPORT);
  const centre = worldToSvg(x, y, VIEWPORT);
  const tip = headingTip(pose, HEADING_LENGTH_M, VIEWPORT);
  const tone = statusTone(robot.operational_status);
  const outside = !isInsideFloor(pose.x_m, pose.y_m, VIEWPORT);
  const label = [
    robot.robot_id,
    statusLabel(robot.operational_status),
    `battery ${formatPercent(robot.battery_percentage)}`,
    stale ? 'possibly stale' : null,
    outside ? 'outside the floor plan' : null,
  ]
    .filter((part) => part !== null)
    .join(', ');

  function onKeyDown(event: KeyboardEvent<SVGGElement>) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      onSelect(robot.robot_id);
    }
  }

  const classes = ['robot', `robot--${tone}`];
  if (stale) classes.push('robot--stale');
  if (selected) classes.push('robot--selected');

  return (
    <g
      className={classes.join(' ')}
      role="button"
      tabIndex={0}
      aria-label={label}
      aria-pressed={selected}
      data-robot-id={robot.robot_id}
      onClick={() => {
        onSelect(robot.robot_id);
      }}
      onKeyDown={onKeyDown}
    >
      <title>{label}</title>
      <circle cx={centre.x} cy={centre.y} r={ROBOT_RADIUS + 6} className="robot__ring" />
      <line x1={centre.x} y1={centre.y} x2={tip.x} y2={tip.y} className="robot__heading" />
      <polygon
        points="-2,-8 12,0 -2,8"
        transform={`translate(${String(tip.x)} ${String(tip.y)}) rotate(${String(svgRotationDeg(pose.yaw_rad))})`}
        className="robot__arrow"
      />
      <circle cx={centre.x} cy={centre.y} r={ROBOT_RADIUS} className="robot__body" />
      <text x={centre.x} y={centre.y} dy="0.35em" className="robot__label">
        {shortRobotId(robot.robot_id)}
      </text>
    </g>
  );
}
