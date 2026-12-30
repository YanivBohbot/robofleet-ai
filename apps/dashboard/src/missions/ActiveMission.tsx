import type { Mission } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import { ProgressBar } from '../fleet/ProgressBar';
import { formatTarget } from './targetPoint';

interface ActiveMissionProps {
  mission: Mission;
  robot: RobotLiveState | undefined;
  canCommand: boolean;
  isCancelling: boolean;
  onCancel: () => void;
}

/** The mission the selected robot is on. */
export function ActiveMission({
  mission,
  robot,
  canCommand,
  isCancelling,
  onCancel,
}: ActiveMissionProps) {
  // The live state can still be about the previous mission: then its progress is not this one's.
  const progress = robot?.mission_id === mission.mission_id ? robot.mission_progress_percent : null;
  return (
    <>
      <p>To {formatTarget(mission.target)}, in metres</p>
      {progress !== null && <ProgressBar percent={progress} />}
      {canCommand && (
        <>
          <div className="button-row">
            <button type="button" className="button" disabled={isCancelling} onClick={onCancel}>
              {isCancelling ? 'Cancelling…' : 'Cancel mission'}
            </button>
          </div>
          <p className="card__note">
            Cancelling does not stop the robot: it goes back to its patrol.
          </p>
        </>
      )}
    </>
  );
}
