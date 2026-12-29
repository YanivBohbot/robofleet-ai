/** What the operator may be told about the driven robot, from its own report only. */
import type { DrivingState } from '../api/manualControl';

export type RobotStatus =
  /** The robot has not sent its first report yet. */
  | 'waiting'
  | 'driving'
  | 'still'
  /** The robot stopped by itself, because it received no valid order. */
  | 'halted'
  /** The backend answers, but the robot has confirmed no order lately. */
  | 'no_report'
  /** The backend confirms no order: it does not answer, or it answers with an error. */
  | 'unconfirmed';

/**
 * A report is older than the order it answers. So the robot "stands still" only if it also accepted
 * an order later than `lastMotionSequence`, the last order to move (0 if there was none).
 */
export function robotStatus(
  report: DrivingState,
  lastMotionSequence: number,
  isRecent: boolean,
): RobotStatus {
  if (report.state === 'HALTED') {
    return 'halted';
  }
  if (!isRecent) {
    return 'no_report';
  }
  if (report.state === null || report.velocity === null) {
    return 'waiting';
  }
  const { linear_x_mps, angular_z_radps } = report.velocity;
  const acceptedLater =
    lastMotionSequence === 0 || (report.last_sequence ?? 0) > lastMotionSequence;
  return linear_x_mps === 0 && angular_z_radps === 0 && acceptedLater ? 'still' : 'driving';
}
