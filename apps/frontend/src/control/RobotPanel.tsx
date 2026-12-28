import { useRef } from 'react';

import type { RobotLiveState } from '../api/types';
import {
  connectivityLabel,
  connectivityTone,
  formatPercent,
  robotName,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { ResetStop } from './ResetStop';
import { RobotPicker } from './RobotPicker';
import { SafetyAlerts, SafetyNotes } from './SafetyReports';
import type { SafetyCommands } from './useSafetyCommands';

interface RobotPanelProps {
  robots: readonly RobotLiveState[];
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  /** Presentation only: the backend refuses the commands of any other role. */
  canCommand: boolean;
  safety: SafetyCommands;
}

/** Choose a robot, see its state, stop it. The panel stays on screen while the page scrolls. */
export function RobotPanel({ robots, selectedId, onSelect, canCommand, safety }: RobotPanelProps) {
  const robot = robots.find((candidate) => candidate.robot_id === selectedId);
  return (
    <section className="panel robot-panel" aria-labelledby="robot-panel-title">
      <RobotPicker robots={robots} selectedId={selectedId} onSelect={onSelect} />
      <h2 id="robot-panel-title" className="panel__title">
        {selectedId === null ? 'Choose a robot' : robotName(selectedId)}
      </h2>
      {selectedId === null ? (
        <p className="empty">Pick it here, on the map or in the table.</p>
      ) : (
        <p className="robot-panel__state">
          <span className="robot-panel__id">{selectedId}</span>
          {robot !== undefined && <LiveState robot={robot} />}
        </p>
      )}
      {canCommand && selectedId !== null && (
        <StopControls
          robotId={selectedId}
          isStopped={robot?.operational_status === 'EMERGENCY_STOPPED'}
          safety={safety}
        />
      )}
      {canCommand && (
        <>
          <SafetyAlerts reports={safety.reports} onDismiss={safety.dismiss} />
          <SafetyNotes reports={safety.reports} />
        </>
      )}
    </section>
  );
}

function LiveState({ robot }: { robot: RobotLiveState }) {
  return (
    <>
      <span className={`status status--${statusTone(robot.operational_status)}`}>
        {statusLabel(robot.operational_status)}
      </span>
      <span className={`badge badge--${connectivityTone(robot.connectivity)}`}>
        {connectivityLabel(robot.connectivity)}
      </span>
      <span className="num">Battery {formatPercent(robot.battery_percentage)}</span>
    </>
  );
}

interface StopControlsProps {
  robotId: string;
  /** From the live state only, never from the button. */
  isStopped: boolean;
  safety: SafetyCommands;
}

function StopControls({ robotId, isStopped, safety }: StopControlsProps) {
  const stopButton = useRef<HTMLButtonElement>(null);
  const report = safety.reports.find((candidate) => candidate.robotId === robotId);
  // The live state can lag behind the robot's own confirmation, or be missing.
  const hasConfirmedStop = report?.command === 'stop' && report.kind === 'confirmed';
  const isResetting = report?.command === 'reset' && report.kind === 'sending';
  return (
    <>
      {/* Never disabled and never asks: every press sends a stop at once. */}
      <button
        ref={stopButton}
        type="button"
        className="stop-button"
        onClick={() => {
          safety.send(robotId, 'stop');
        }}
      >
        Emergency stop {robotName(robotId)}
      </button>
      <p className="robot-panel__note">Simulated robots. Not a certified safety system.</p>
      {(isStopped || hasConfirmedStop) && (
        <ResetStop
          key={robotId}
          robotId={robotId}
          isSending={isResetting}
          onReset={() => {
            safety.send(robotId, 'reset');
            // The reset controls go away with the stop: keep keyboard users in this panel.
            stopButton.current?.focus();
          }}
        />
      )}
    </>
  );
}
