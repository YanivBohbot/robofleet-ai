import { useQuery } from '@tanstack/react-query';

import { ApiError, NetworkError } from '../api/http';
import { isRobotId, parseRobot, robotPath } from '../api/robots';
import { ContractError, parseRobotLiveState, type RobotLiveState } from '../api/types';
import { useAuthedRequest } from '../auth/AuthContext';
import type { FleetViewProps } from '../fleet/OverviewView';
import {
  NO_VALUE,
  connectivityLabel,
  connectivityTone,
  formatMetres,
  formatPercent,
  formatSimTime,
  formatTemperature,
  statusLabel,
  statusTone,
} from '../fleet/format';
import { formatLag, isPossiblyStale, lagSeconds } from '../fleet/freshness';
import { LIVE_POLL_MS } from '../fleet/useLiveSnapshot';

export function robotRequestError(error: unknown, what: string): string {
  if (error instanceof ApiError && error.status === 404) {
    return `This robot is not registered (404), so it has no ${what}.`;
  }
  if (error instanceof ApiError && error.status === 503) {
    return 'Live state is unavailable: the backend cannot reach its read model.';
  }
  if (
    error instanceof NetworkError ||
    (error instanceof ApiError && (error.status === 502 || error.status === 504))
  ) {
    return 'The backend cannot be reached.';
  }
  if (error instanceof ApiError) {
    return `The ${what} request failed (HTTP ${String(error.status)}).`;
  }
  if (error instanceof ContractError) {
    return `The ${what} response does not match the API contract.`;
  }
  return `The ${what} request failed.`;
}

/**
 * GET /api/v1/robots/{id}/live every second, while the tab is shown. The raw body is kept next
 * to the parsed state, so the page can show exactly what the API sent.
 */
function useRobotLive(robotId: string | null) {
  const request = useAuthedRequest();
  return useQuery({
    queryKey: ['robot-live', robotId],
    queryFn: async ({ signal }) => {
      const raw = await request(robotPath(robotId ?? '', '/live'), { signal });
      return { raw, state: parseRobotLiveState(raw) };
    },
    enabled: robotId !== null,
    refetchInterval: LIVE_POLL_MS,
    retry: false,
  });
}

function useRobotRecord(robotId: string | null) {
  const request = useAuthedRequest();
  return useQuery({
    queryKey: ['registry', 'robot', robotId],
    queryFn: async ({ signal }) => parseRobot(await request(robotPath(robotId ?? ''), { signal })),
    enabled: robotId !== null,
    retry: false,
    // The registry record changes rarely; the live state is what polls.
    staleTime: 60_000,
  });
}

function degrees(radians: number): string {
  return `${((radians * 180) / Math.PI).toFixed(1)}°`;
}

function Telemetry({ robot, newestMs }: { robot: RobotLiveState; newestMs: number | null }) {
  const lag = lagSeconds(robot, newestMs);
  const { pose } = robot;
  return (
    <dl className="facts">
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
        <dt>x (map frame, east)</dt>
        <dd className="num">{pose === null ? NO_VALUE : formatMetres(pose.x_m)}</dd>
      </div>
      <div>
        <dt>y (map frame, north)</dt>
        <dd className="num">{pose === null ? NO_VALUE : formatMetres(pose.y_m)}</dd>
      </div>
      <div>
        <dt>Yaw (from +x, counter-clockwise)</dt>
        <dd className="num">
          {pose === null ? NO_VALUE : `${pose.yaw_rad.toFixed(3)} rad, ${degrees(pose.yaw_rad)}`}
        </dd>
      </div>
      <div>
        <dt>Last seen (sim clock, UTC)</dt>
        <dd className="num">{formatSimTime(robot.last_seen_at)}</dd>
      </div>
      <div>
        <dt>Lag behind the newest robot</dt>
        <dd>
          {formatLag(lag)}
          {isPossiblyStale(lag) && <span className="flag flag--warn">Possibly stale</span>}
        </dd>
      </div>
      <div>
        <dt>Battery</dt>
        <dd className="num">
          {formatPercent(robot.battery_percentage, 1)}
          {robot.charging === true
            ? ', charging'
            : robot.charging === false
              ? ', not charging'
              : ''}
        </dd>
      </div>
      <div>
        <dt>Temperature</dt>
        <dd className="num">{formatTemperature(robot.temperature_c)}</dd>
      </div>
      <div>
        <dt>Mission</dt>
        <dd>
          {robot.mission_id ?? NO_VALUE}
          {robot.mission_progress_percent !== null &&
            `, ${formatPercent(robot.mission_progress_percent, 1)}`}
        </dd>
      </div>
    </dl>
  );
}

function RegistryRecord({ robotId }: { robotId: string }) {
  const record = useRobotRecord(robotId);
  if (record.isPending) {
    return <p className="empty">Loading the registry record…</p>;
  }
  if (record.isError) {
    return (
      <p className="form-error" role="alert">
        {robotRequestError(record.error, 'registry record')}
      </p>
    );
  }
  const robot = record.data;
  return (
    <dl className="facts">
      <div>
        <dt>Serial number</dt>
        <dd>{robot.serial_number}</dd>
      </div>
      <div>
        <dt>Model</dt>
        <dd>{robot.model}</dd>
      </div>
      <div>
        <dt>Site</dt>
        <dd>{robot.site_id}</dd>
      </div>
      <div>
        <dt>Lifecycle</dt>
        <dd>{robot.lifecycle_state}</dd>
      </div>
      <div>
        <dt>Firmware</dt>
        <dd>{robot.firmware_version ?? 'not reported'}</dd>
      </div>
      <div>
        <dt>Software</dt>
        <dd>{robot.software_version ?? 'not reported'}</dd>
      </div>
      <div className="facts__wide">
        <dt>Capabilities</dt>
        <dd>{robot.capabilities.length === 0 ? 'none' : robot.capabilities.join(', ')}</dd>
      </div>
      <div className="facts__wide">
        <dt>Registered at (backend clock, UTC)</dt>
        <dd className="num">{robot.registered_at}</dd>
      </div>
    </dl>
  );
}

/**
 * Robotics engineer view: one robot's telemetry from GET /api/v1/robots/{id}/live (polled), its
 * registry record from GET /api/v1/robots/{id}, and the raw live JSON. Robot payloads are untrusted:
 * the raw JSON is rendered as React text inside <pre>, never as HTML.
 */
export function DiagnosticsView({
  items,
  newestMs,
  hasData,
  isError,
  selectedId,
  onSelect,
}: FleetViewProps) {
  // The shared selection, or the first robot. Ids are checked before they go into a path.
  const candidate = selectedId ?? items[0]?.robot_id ?? null;
  const robotId = candidate !== null && isRobotId(candidate) ? candidate : null;
  const live = useRobotLive(robotId);

  return (
    <main className="page page--diag">
      <section className="panel panel--sky picker" aria-labelledby="picker-title">
        <h2 id="picker-title" className="panel__title">
          Robots <span className="panel__count">{hasData ? items.length : ''}</span>
        </h2>
        {!hasData && <p className="empty">{isError ? 'No live data yet.' : 'Loading…'}</p>}
        <ul className="picker__list">
          {items.map((robot) => (
            <li key={robot.robot_id}>
              <button
                type="button"
                className="picker__item"
                aria-pressed={robot.robot_id === robotId}
                onClick={() => {
                  onSelect(robot.robot_id);
                }}
              >
                <span className="picker__id">{robot.robot_id}</span>
                <span className={`status status--${statusTone(robot.operational_status)}`}>
                  {statusLabel(robot.operational_status)}
                </span>
              </button>
            </li>
          ))}
        </ul>
      </section>

      <div className="page__main">
        {candidate !== null && robotId === null && (
          <p className="form-error" role="alert">
            This robot id does not match the expected format, so it cannot be requested.
          </p>
        )}
        {robotId === null ? (
          <section className="panel">
            <p className="empty">Pick a robot to see its telemetry.</p>
          </section>
        ) : (
          <>
            <section className="panel" aria-labelledby="telemetry-title">
              <div className="panel__head">
                <h2 id="telemetry-title" className="panel__title">
                  Telemetry of {robotId}
                </h2>
                <p className="table-note">
                  GET /api/v1/robots/{'{id}'}/live, every 1 s. Poses are REP-103, map frame, SI
                  units.
                </p>
              </div>
              {live.isError && (
                <p className="form-error" role="alert">
                  {robotRequestError(live.error, 'live state')}
                  {live.data !== undefined && ' Showing the last answer.'}
                </p>
              )}
              {live.data === undefined ? (
                !live.isError && <p className="empty">Loading the live state…</p>
              ) : (
                <Telemetry robot={live.data.state} newestMs={newestMs} />
              )}
            </section>
            <div className="diag__pair">
              <section className="panel" aria-labelledby="record-title">
                <h2 id="record-title" className="panel__title">
                  Registry record
                </h2>
                <RegistryRecord robotId={robotId} />
              </section>
              <section className="panel" aria-labelledby="raw-title">
                <div className="panel__head">
                  <h2 id="raw-title" className="panel__title">
                    Raw live JSON
                  </h2>
                  <p className="table-note">Exactly what the API sent, shown as text.</p>
                </div>
                <pre className="raw" tabIndex={0} aria-labelledby="raw-title">
                  {live.data === undefined ? '' : JSON.stringify(live.data.raw, null, 2)}
                </pre>
              </section>
            </div>
          </>
        )}
      </div>
    </main>
  );
}
