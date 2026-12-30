import { useCallback, useState } from 'react';

import { isActiveMission } from '../api/missions';
import { DrivePanel } from '../control/DrivePanel';
import { RobotPanel } from '../control/RobotPanel';
import { useManualDriving } from '../control/useManualDriving';
import type { SafetyCommands } from '../control/useSafetyCommands';
import { ActivityTable } from '../operations/ActivityTable';
import { FloorView, FloorViewToggle, type FloorViewMode } from '../floorMap/FloorView';
import { shortRobotId } from '../fleet/format';
import { isInMotion } from '../operations/operations';
import type { FleetViewProps } from './OverviewView';
import { MissionList } from '../missions/MissionList';
import { MissionPanel } from '../missions/MissionPanel';
import { draftOf, readDraft, snapToNamedPoint, type TargetDraft } from '../missions/targetPoint';
import { useMissions } from '../missions/useMissions';

interface OperationsViewProps extends FleetViewProps {
  /** Presentation only: the backend refuses the commands of any other role. */
  canCommand: boolean;
  safety: SafetyCommands;
}

/**
 * Fleet operator view: a large floor map (2D, or 3D on demand), and next to it the controls of the
 * selected robot (emergency stop, driving by hand, mission) and the last missions. The robots table
 * is under the map.
 */
export function OperationsView({
  items,
  newestMs,
  hasData,
  isError,
  selectedId,
  onSelect,
  canCommand,
  safety,
}: OperationsViewProps) {
  const missionsQuery = useMissions();
  const manualDriving = useManualDriving(selectedId);
  // The point being chosen, with its robot: a point chosen for one robot is never sent to another.
  const [choice, setChoice] = useState<{ robotId: string; draft: TargetDraft } | null>(null);

  const [floorView, setFloorView] = useState<FloorViewMode>('2d');
  const [hasLost3D, setHasLost3D] = useState(false);

  const missions = missionsQuery.data ?? [];
  const activeMissions = missions.filter(isActiveMission);
  const missionOfSelected = activeMissions.find((mission) => mission.robot_id === selectedId);
  const isChoosing =
    choice !== null && choice.robotId === selectedId && missionOfSelected === undefined;
  const draft = isChoosing ? choice.draft : null;

  const safetyWhileDriving: SafetyCommands = {
    ...safety,
    send: (robotId, command) => {
      if (command === 'stop') {
        // First, so that no drive request keeps the browser's connections from the stop.
        manualDriving.endForEmergencyStop(robotId);
      }
      safety.send(robotId, command);
    },
  };

  const leaveLost3D = useCallback(() => {
    setHasLost3D(true);
    setFloorView('2d');
  }, []);

  function changeFloorView(mode: FloorViewMode) {
    setHasLost3D(false);
    setFloorView(mode);
  }

  function selectRobot(robotId: string) {
    if (robotId !== selectedId) {
      setChoice(null);
    }
    onSelect(robotId);
  }

  function changeDraft(next: TargetDraft) {
    if (selectedId !== null) {
      setChoice({ robotId: selectedId, draft: next });
    }
  }

  function endChoice(robotId: string) {
    setChoice((current) => (current?.robotId === robotId ? null : current));
  }

  return (
    <main className="page operations">
      <section className="panel operations__map" aria-labelledby="ops-map-title">
        <div className="panel__head">
          <h2 id="ops-map-title" className="panel__title">
            Floor map
          </h2>
          <FloorViewToggle mode={floorView} onChange={changeFloorView} />
          {isChoosing && (
            <p className="choose-hint" role="status">
              {floorView === '2d'
                ? `Click where ${shortRobotId(choice.robotId)} must go.`
                : `Choose A to E or x and y for ${shortRobotId(choice.robotId)}. Clicks on the floor work in 2D only.`}{' '}
              Nothing is sent yet. Escape leaves.
            </p>
          )}
        </div>
        {hasLost3D && (
          <p className="notice" role="status">
            The 3D view stopped working. Showing the 2D map.
          </p>
        )}
        {hasData ? (
          <FloorView
            mode={floorView}
            canFollow
            onContextLost={leaveLost3D}
            items={items}
            newestMs={newestMs}
            selectedId={selectedId}
            onSelect={selectRobot}
            drivenReport={
              manualDriving.driving.kind === 'driving' ? manualDriving.report : undefined
            }
            missions={activeMissions}
            chosenTarget={draft === null ? null : readDraft(draft)}
            onChoosePoint={
              isChoosing
                ? (point) => {
                    changeDraft(draftOf(snapToNamedPoint(point)));
                  }
                : undefined
            }
          />
        ) : (
          <p className="empty">{isError ? 'No live data yet.' : 'Loading the fleet…'}</p>
        )}
      </section>

      <aside className="operations__side" aria-label="Robot controls and missions">
        <RobotPanel
          robots={items}
          selectedId={selectedId}
          onSelect={selectRobot}
          canCommand={canCommand}
          safety={safetyWhileDriving}
        />
        {canCommand && selectedId !== null && (
          <DrivePanel key={selectedId} robotId={selectedId} manualDriving={manualDriving} />
        )}
        {selectedId !== null && (
          <MissionPanel
            robotId={selectedId}
            robot={items.find((robot) => robot.robot_id === selectedId)}
            activeMissions={activeMissions}
            canCommand={canCommand}
            draft={draft}
            onDraftChange={changeDraft}
            onChosen={endChoice}
          />
        )}
        <MissionList missions={missionsQuery.data} isError={missionsQuery.isError} />
      </aside>

      <section className="panel operations__robots" aria-labelledby="ops-title">
        <div className="panel__head">
          <h2 id="ops-title" className="panel__title">
            Robots in motion{' '}
            <span className="panel__count">
              {hasData
                ? `${String(items.filter(isInMotion).length)} of ${String(items.length)}`
                : ''}
            </span>
          </h2>
          {hasData && <p className="table-note">Ages use the simulator clock.</p>}
        </div>
        {hasData && items.length === 0 && <p className="empty">No robots are registered yet.</p>}
        {items.length > 0 && (
          <ActivityTable
            items={items}
            newestMs={newestMs}
            selectedId={selectedId}
            onSelect={selectRobot}
            missions={missions}
          />
        )}
      </section>
    </main>
  );
}
