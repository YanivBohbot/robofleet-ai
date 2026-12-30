import type { Mission } from '../api/missions';
import type { RobotLiveState } from '../api/types';
import { formatTarget } from '../missions/targetPoint';
import {
  NO_VALUE,
  connectivityLabel,
  connectivityTone,
  formatSimTime,
  shortMissionId,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { formatLag, isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { isInMotion, operationsOrder } from './operations';
import { ProgressBar } from '../missions/ProgressBar';

/** Where the robot goes. The id alone when the mission is not among the last ones. */
function missionText(missionId: string | null, missions: readonly Mission[]): string {
  if (missionId === null) {
    return NO_VALUE;
  }
  const mission = missions.find((candidate) => candidate.mission_id === missionId);
  return mission === undefined ? shortMissionId(missionId) : `To ${formatTarget(mission.target)}`;
}

interface RowsProps {
  robots: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  missions: readonly Mission[];
}

function Rows({ robots, newestMs, selectedId, onSelect, missions }: RowsProps) {
  return (
    <>
      {robots.map((robot) => {
        const lag = lagSeconds(robot, newestMs);
        const stale = isPossiblyStale(lag);
        const selected = robot.robot_id === selectedId;
        return (
          <tr
            key={robot.robot_id}
            className={selected ? 'is-selected' : undefined}
            data-robot-id={robot.robot_id}
          >
            <th scope="row">
              <button
                type="button"
                className="robot-link"
                aria-pressed={selected}
                onClick={() => {
                  onSelect(robot.robot_id);
                }}
              >
                {robot.robot_id}
              </button>
            </th>
            <td>
              <span className={`status status--${statusTone(robot.operational_status)}`}>
                {statusLabel(robot.operational_status)}
              </span>
            </td>
            <td>{missionText(robot.mission_id, missions)}</td>
            <td>
              {robot.mission_progress_percent === null ? (
                NO_VALUE
              ) : (
                <ProgressBar percent={robot.mission_progress_percent} />
              )}
            </td>
            <td>
              <span className={`badge badge--${connectivityTone(robot.connectivity)}`}>
                {connectivityLabel(robot.connectivity)}
              </span>
            </td>
            <td>
              <span className="seen">
                <span className="num">{formatSimTime(robot.last_seen_at)}</span>
                <span className={`seen__lag${stale ? ' seen__lag--stale' : ''}`}>
                  {formatLag(lag)}
                </span>
                {stale && <span className="flag flag--warn">Possibly stale</span>}
              </span>
            </td>
          </tr>
        );
      })}
    </>
  );
}

interface ActivityTableProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  missions: readonly Mission[];
}

/** Every robot, the ones in motion first, with mission progress, connectivity and data age. */
export function ActivityTable({
  items,
  newestMs,
  selectedId,
  onSelect,
  missions,
}: ActivityTableProps) {
  const ordered = operationsOrder(items);
  const moving = ordered.filter(isInMotion);
  const others = ordered.filter((robot) => !isInMotion(robot));
  return (
    <div className="table-wrap">
      <table className="fleet-table" aria-label="Robots by activity">
        <thead>
          <tr>
            <th scope="col">Robot</th>
            <th scope="col">Status</th>
            <th scope="col">Mission</th>
            <th scope="col">Mission progress</th>
            <th scope="col">Connectivity</th>
            <th scope="col">Last seen (sim clock, UTC)</th>
          </tr>
        </thead>
        <tbody>
          <tr className="group-row">
            <th scope="colgroup" colSpan={6}>
              In motion ({moving.length})
            </th>
          </tr>
          {moving.length === 0 && (
            <tr>
              <td colSpan={6} className="empty">
                No robot is moving or on a mission right now.
              </td>
            </tr>
          )}
          <Rows
            robots={moving}
            newestMs={newestMs}
            selectedId={selectedId}
            onSelect={onSelect}
            missions={missions}
          />
        </tbody>
        {others.length > 0 && (
          <tbody className="is-quiet">
            <tr className="group-row">
              <th scope="colgroup" colSpan={6}>
                Not moving ({others.length})
              </th>
            </tr>
            <Rows
              robots={others}
              newestMs={newestMs}
              selectedId={selectedId}
              onSelect={onSelect}
              missions={missions}
            />
          </tbody>
        )}
      </table>
    </div>
  );
}
