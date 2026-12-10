import type { RobotLiveState } from '../api/types';
import type { FleetViewProps } from '../fleet/OverviewView';
import {
  NO_VALUE,
  connectivityLabel,
  connectivityTone,
  formatPercent,
  formatSimTime,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { formatLag, isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { isInMotion, operationsOrder } from '../fleet/operations';
import { WarehouseMap } from '../fleet/WarehouseMap';

function ProgressCell({ robot }: { robot: RobotLiveState }) {
  const value = robot.mission_progress_percent;
  if (value === null) {
    return <>{NO_VALUE}</>;
  }
  const clamped = Math.min(Math.max(value, 0), 100);
  return (
    <span className="progress">
      <span className="progress__track" aria-hidden="true">
        <span className="progress__fill" style={{ width: `${String(clamped)}%` }} />
      </span>
      <span className="num">{formatPercent(value)}</span>
    </span>
  );
}

interface RowsProps {
  robots: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
}

function Rows({ robots, newestMs, selectedId, onSelect }: RowsProps) {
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
            <td>{robot.mission_id ?? NO_VALUE}</td>
            <td>
              <ProgressCell robot={robot} />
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

/**
 * Fleet operator view: robots on a mission and moving first, with mission progress, connectivity
 * and data age, next to a compact 2D floor map. Display only: there are no command controls,
 * because commands (missions, teleoperation, E-stop) are not implemented (Phase 4).
 */
export function OperationsView({
  items,
  newestMs,
  hasData,
  isError,
  selectedId,
  onSelect,
}: FleetViewProps) {
  const ordered = operationsOrder(items);
  const moving = ordered.filter(isInMotion);
  const others = ordered.filter((robot) => !isInMotion(robot));
  const onMission = moving.filter((robot) => robot.operational_status === 'EXECUTING_MISSION');

  return (
    <main className="page page--split">
      <div className="page__main">
        <section className="panel" aria-labelledby="ops-title">
          <div className="panel__head">
            <h2 id="ops-title" className="panel__title">
              Robots in motion{' '}
              <span className="panel__count">
                {hasData ? `${String(moving.length)} of ${String(items.length)}` : ''}
              </span>
            </h2>
            {hasData && (
              <p className="table-note">
                {onMission.length} on a mission, {moving.length - onMission.length} moving without
                one. Ages use the simulator clock.
              </p>
            )}
          </div>
          {!hasData && (
            <p className="empty">{isError ? 'No live data yet.' : 'Loading the fleet…'}</p>
          )}
          {hasData && items.length === 0 && <p className="empty">No robots are registered yet.</p>}
          {items.length > 0 && (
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
                    />
                  </tbody>
                )}
              </table>
            </div>
          )}
        </section>
        <section className="panel panel--note" aria-labelledby="ops-commands-title">
          <h2 id="ops-commands-title" className="panel__title">
            Commands are not available yet
          </h2>
          <p>
            Sending missions, teleoperation and the emergency stop are planned for Phase 4 and are
            not implemented. This view only shows the simulated fleet. Safety limits and the E-stop
            belong to the simulated safety controller inside the simulator, not to this console.
          </p>
        </section>
      </div>
      <aside className="page__side" aria-label="Floor map">
        <section className="panel panel--compact-map" aria-labelledby="ops-map-title">
          <h2 id="ops-map-title" className="panel__title">
            Floor map
          </h2>
          {hasData ? (
            <WarehouseMap
              items={items}
              newestMs={newestMs}
              selectedId={selectedId}
              onSelect={onSelect}
            />
          ) : (
            <p className="empty">No live data yet.</p>
          )}
        </section>
      </aside>
    </main>
  );
}
