import type { Pose } from '../api/types';
import {
  SNAP_DISTANCE_M,
  shortestAngleDelta,
  wrapAngle,
  type GlideStep,
  type PlanarPose,
} from './sceneGeometry';

/**
 * The driven robot is drawn at a steady speed toward its last report. A new pose comes about every
 * 100 ms, but some answers repeat the last one, and the next pose is then 200 ms later. A longer
 * glide hides more of these pauses, and shows the robot later: 150 ms is the limit for driving.
 */
export const REPORT_GLIDE_MS = 150;

export interface ReportGlide {
  report: Pose;
  from: PlanarPose;
  startedMs: number;
}

/** Where the robot is drawn on the way to its last report. */
export function poseOnGlide({ report, from, startedMs }: ReportGlide, nowMs: number): GlideStep {
  const share = Math.min(Math.max((nowMs - startedMs) / REPORT_GLIDE_MS, 0), 1);
  const dx = report.x_m - from.xM;
  const dy = report.y_m - from.yM;
  if (share === 1 || Math.hypot(dx, dy) > SNAP_DISTANCE_M) {
    return { pose: planarPose(report), settled: true };
  }
  return {
    pose: {
      xM: from.xM + dx * share,
      yM: from.yM + dy * share,
      yawRad: wrapAngle(from.yawRad + shortestAngleDelta(from.yawRad, report.yaw_rad) * share),
    },
    settled: false,
  };
}

export function planarPose(pose: Pose): PlanarPose {
  return { xM: pose.x_m, yM: pose.y_m, yawRad: wrapAngle(pose.yaw_rad) };
}
