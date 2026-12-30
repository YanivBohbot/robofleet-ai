import type { RobotLiveState } from '../api/types';
import {
  LOW_BATTERY_PERCENT,
  NO_VALUE,
  connectivityLabel,
  connectivityTone,
  formatPercent,
  formatSimTime,
  formatTemperature,
  shortMissionId,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { formatLag, isPossiblyStale, lagSeconds } from '../fleet/freshness';

interface FleetTableProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
  /** Adds a Details button per row (opens Diagnostics, or selects when the role lacks it). */
  onDetails?: ((robotId: string) => void) | undefined;
}

/** Ring colour by level: under the low-battery hint, under half, or above. */
export function gaugeTone(value: number): 'critical' | 'warn' | 'ok' {
  if (value < LOW_BATTERY_PERCENT) {
    return 'critical';
  }
  return value < 50 ? 'warn' : 'ok';
}

/** A small ring gauge, decoration next to the number (the number is the information). */
function Gauge({ value }: { value: number }) {
  return (
    <svg
      className={`gauge gauge--${gaugeTone(value)}`}
      viewBox="0 0 36 36"
      aria-hidden="true"
      focusable="false"
    >
      <circle className="gauge__track" cx="18" cy="18" r="14" />
      <circle
        className="gauge__fill"
        cx="18"
        cy="18"
        r="14"
        pathLength={100}
        strokeDasharray={`${String(value)} 100`}
        transform="rotate(-90 18 18)"
      />
    </svg>
  );
}

function BatteryCell({ robot }: { robot: RobotLiveState }) {
  const value = robot.battery_percentage;
  if (value === null) {
    return <>{NO_VALUE}</>;
  }
  const clamped = Math.min(Math.max(value, 0), 100);
  const low = value < LOW_BATTERY_PERCENT;
  return (
    <span className="battery">
      <Gauge value={clamped} />
      <span className="num">{formatPercent(value)}</span>
      {robot.charging === true && <span className="battery__charging">charging</span>}
      {low && <span className="visually-hidden"> (low)</span>}
    </span>
  );
}

function MissionCell({ robot }: { robot: RobotLiveState }) {
  if (robot.mission_id === null && robot.mission_progress_percent === null) {
    return <>{NO_VALUE}</>;
  }
  return (
    <span className="mission">
      <span className="num">{formatPercent(robot.mission_progress_percent)}</span>
      {robot.mission_id !== null && (
        <span className="mission__id">{shortMissionId(robot.mission_id)}</span>
      )}
    </span>
  );
}

export function FleetTable({ items, newestMs, selectedId, onSelect, onDetails }: FleetTableProps) {
  return (
    <div className="table-wrap">
      <table className="fleet-table" aria-label="Fleet">
        <thead>
          <tr>
            <th scope="col">Robot</th>
            <th scope="col">Connectivity</th>
            <th scope="col">Status</th>
            <th scope="col" className="col-battery">
              Battery
            </th>
            <th scope="col" className="col-num">
              Temperature
            </th>
            <th scope="col">Mission progress</th>
            <th scope="col">Last seen (sim clock, UTC)</th>
            {onDetails !== undefined && (
              <th scope="col">
                <span className="visually-hidden">Details</span>
              </th>
            )}
          </tr>
        </thead>
        <tbody>
          {items.map((robot) => {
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
                  <span className={`badge badge--${connectivityTone(robot.connectivity)}`}>
                    {connectivityLabel(robot.connectivity)}
                  </span>
                </td>
                <td>
                  <span className={`status status--${statusTone(robot.operational_status)}`}>
                    {statusLabel(robot.operational_status)}
                  </span>
                </td>
                <td className="col-battery">
                  <BatteryCell robot={robot} />
                </td>
                <td className="col-num num">{formatTemperature(robot.temperature_c)}</td>
                <td>
                  <MissionCell robot={robot} />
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
                {onDetails !== undefined && (
                  <td className="col-action">
                    <button
                      type="button"
                      className="link-button"
                      // Starts with the visible text (WCAG 2.5.3, label in name).
                      aria-label={`Details of ${robot.robot_id}`}
                      onClick={() => {
                        onDetails(robot.robot_id);
                      }}
                    >
                      Details
                    </button>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
