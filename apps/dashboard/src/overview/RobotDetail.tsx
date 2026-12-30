import type { RobotLiveState } from '../api/types';
import {
  NO_VALUE,
  connectivityLabel,
  connectivityTone,
  formatMetres,
  formatPercent,
  formatSimTime,
  formatTemperature,
  formatYaw,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { formatLag, isPossiblyStale, lagSeconds } from '../fleet/freshness';

interface RobotDetailProps {
  robot: RobotLiveState | null;
  newestMs: number | null;
}

/** Full live state of the selected robot, read from the polled snapshot (no extra request). */
export function RobotDetail({ robot, newestMs }: RobotDetailProps) {
  if (robot === null) {
    return (
      <section className="panel detail" aria-labelledby="detail-title">
        <h2 id="detail-title" className="panel__title">
          Robot detail
        </h2>
        <p className="empty">Select a robot on the map or in the table to see its live state.</p>
      </section>
    );
  }
  const lag = lagSeconds(robot, newestMs);
  const stale = isPossiblyStale(lag);
  const { pose } = robot;
  return (
    <section className="panel detail" aria-labelledby="detail-title">
      <h2 id="detail-title" className="panel__title">
        {robot.robot_id}
      </h2>
      <dl className="detail__list">
        <div>
          <dt>Connectivity</dt>
          <dd>
            <span className={`badge badge--${connectivityTone(robot.connectivity)}`}>
              {connectivityLabel(robot.connectivity)}
            </span>
          </dd>
        </div>
        <div>
          <dt>Status</dt>
          <dd>
            <span className={`status status--${statusTone(robot.operational_status)}`}>
              {statusLabel(robot.operational_status)}
            </span>
          </dd>
        </div>
        <div>
          <dt>Position (map frame)</dt>
          <dd className="num">
            {pose === null ? NO_VALUE : `x ${formatMetres(pose.x_m)}, y ${formatMetres(pose.y_m)}`}
          </dd>
        </div>
        <div>
          <dt>Heading (yaw)</dt>
          <dd className="num">{pose === null ? NO_VALUE : formatYaw(pose.yaw_rad)}</dd>
        </div>
        <div>
          <dt>Battery</dt>
          <dd className="num">
            {formatPercent(robot.battery_percentage, 1)}
            {robot.charging === true && ', charging'}
          </dd>
        </div>
        <div>
          <dt>Temperature</dt>
          <dd className="num">{formatTemperature(robot.temperature_c)}</dd>
        </div>
        <div>
          <dt>Mission</dt>
          <dd>{robot.mission_id ?? NO_VALUE}</dd>
        </div>
        <div>
          <dt>Mission progress</dt>
          <dd className="num">{formatPercent(robot.mission_progress_percent, 1)}</dd>
        </div>
        <div>
          <dt>Last seen (sim clock, UTC)</dt>
          <dd className="num">{formatSimTime(robot.last_seen_at)}</dd>
        </div>
        <div>
          <dt>Behind newest robot</dt>
          <dd>
            {formatLag(lag)}
            {stale && <span className="flag flag--warn">Possibly stale</span>}
          </dd>
        </div>
      </dl>
    </section>
  );
}
