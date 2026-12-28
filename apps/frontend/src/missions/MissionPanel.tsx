import { useRef } from 'react';

import type { Mission, MissionTarget } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import { robotName } from '../fleet/format';
import { ActiveMission } from './ActiveMission';
import { missionProblem, type MissionProblem } from './missionText';
import { TargetChooser } from './TargetChooser';
import { EMPTY_DRAFT, type TargetDraft } from './targetPoint';
import { useCancelMission, useSendMission } from './useMissions';

interface MissionPanelProps {
  robotId: string;
  robot: RobotLiveState | undefined;
  /** Of the whole fleet: an answer can arrive after another robot is selected. */
  activeMissions: readonly Mission[];
  /** Presentation only: the backend refuses the commands of any other role. */
  canCommand: boolean;
  /** The point being chosen, or null outside the choose mode. The map fills it in too. */
  draft: TargetDraft | null;
  onDraftChange: (draft: TargetDraft) => void;
  /** Ends the choose mode of this robot. */
  onChosen: (robotId: string) => void;
}

/** Send the selected robot to a point, follow it, cancel. */
export function MissionPanel({
  robotId,
  robot,
  activeMissions,
  canCommand,
  draft,
  onDraftChange,
  onChosen,
}: MissionPanelProps) {
  const sendMission = useSendMission();
  const cancelMission = useCancelMission();
  const title = useRef<HTMLHeadingElement>(null);
  const openButton = useRef<HTMLButtonElement>(null);

  const mission = activeMissions.find((active) => active.robot_id === robotId);
  // A request belongs to its robot: it must not block the buttons of the others.
  const isSending = sendMission.isPending && sendMission.variables.robotId === robotId;
  const isCancelling =
    cancelMission.isPending && cancelMission.variables.mission_id === mission?.mission_id;

  function send(target: MissionTarget) {
    // The form goes away when the robot accepts: move keyboard users to the title before that.
    title.current?.focus();
    sendMission.mutate(
      { robotId, target },
      {
        onSuccess: () => {
          onChosen(robotId);
        },
      },
    );
  }

  function leave() {
    onChosen(robotId);
    // The Cancel button that had the focus is gone.
    openButton.current?.focus();
  }

  // Each problem goes away by itself once the missions prove it wrong or out of date.
  const sentRobot = sendMission.variables?.robotId;
  const sendFailed =
    sendMission.isError && !activeMissions.some((active) => active.robot_id === sentRobot);
  const cancelledId = cancelMission.variables?.mission_id;
  const cancelFailed =
    cancelMission.isError && activeMissions.some((active) => active.mission_id === cancelledId);

  return (
    <section className="panel" aria-labelledby="mission-panel-title">
      <h2 ref={title} id="mission-panel-title" className="panel__title" tabIndex={-1}>
        Mission of {robotName(robotId)}
      </h2>
      {/* Always in the page, so that screen readers announce the changes. */}
      <p role="status" className="active-mission__state">
        {mission === undefined
          ? ''
          : mission.state === 'ASSIGNED'
            ? 'Waiting for the robot to confirm'
            : 'On its way'}
      </p>
      {mission !== undefined && (
        <ActiveMission
          mission={mission}
          robot={robot}
          canCommand={canCommand}
          isCancelling={isCancelling}
          onCancel={() => {
            cancelMission.mutate(mission);
          }}
        />
      )}
      {mission === undefined && !canCommand && <p className="empty">Not on a mission.</p>}
      {mission === undefined && canCommand && (
        <>
          <button
            ref={openButton}
            type="button"
            className={draft === null ? 'button button--primary' : 'button'}
            aria-expanded={draft !== null}
            disabled={isSending}
            onClick={() => {
              if (draft === null) {
                onDraftChange(EMPTY_DRAFT);
              } else {
                leave();
              }
            }}
          >
            Send to a point
          </button>
          {draft !== null && (
            <TargetChooser
              robotId={robotId}
              draft={draft}
              onChange={onDraftChange}
              isSending={isSending}
              onSend={send}
              onLeave={leave}
            />
          )}
        </>
      )}
      {sendFailed && (
        <ProblemAlert
          problem={missionProblem(
            'send',
            robotName(sendMission.variables.robotId),
            sendMission.error,
          )}
          onDismiss={sendMission.reset}
        />
      )}
      {cancelFailed && (
        <ProblemAlert
          problem={missionProblem(
            'cancel',
            robotName(cancelMission.variables.robot_id),
            cancelMission.error,
          )}
          onDismiss={cancelMission.reset}
        />
      )}
    </section>
  );
}

function ProblemAlert({ problem, onDismiss }: { problem: MissionProblem; onDismiss: () => void }) {
  return (
    <div className="form-error mission-problem" role="alert">
      <p className="mission-problem__headline">{problem.headline}</p>
      <p>{problem.detail}</p>
      <button type="button" className="button button--small" onClick={onDismiss}>
        Dismiss
      </button>
    </div>
  );
}
