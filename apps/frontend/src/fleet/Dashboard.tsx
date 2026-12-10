import { useState } from 'react';

import { ApiError, NetworkError } from '../api/http';
import { ContractError } from '../api/types';
import { AssistantPanel } from '../assistant/AssistantPanel';
import { useAuth } from '../auth/AuthContext';
import { hasWebGL } from '../fleet3d/webgl';
import { FleetTable } from './FleetTable';
import { FloorView, FloorViewToggle, type FloorViewMode } from './FloorView';
import { formatSimTime } from './format';
import { newestSeenAtMs } from './freshness';
import { RobotDetail } from './RobotDetail';
import { useLiveSnapshot, useNow } from './useLiveSnapshot';

function roleLabel(role: string): string {
  return role
    .toLowerCase()
    .split('_')
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

export function liveErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.status === 503) {
    return 'Live state is unavailable: the backend cannot reach its read model.';
  }
  // The Vite dev proxy answers 502 (or 504) when the backend is not listening.
  if (
    error instanceof NetworkError ||
    (error instanceof ApiError && (error.status === 502 || error.status === 504))
  ) {
    return 'The backend cannot be reached.';
  }
  if (error instanceof ApiError) {
    return `The live state request failed (HTTP ${String(error.status)}).`;
  }
  if (error instanceof ContractError) {
    return 'The live state response does not match the API contract.';
  }
  return 'The live state request failed.';
}

function formatAge(ms: number): string {
  const seconds = Math.max(0, ms) / 1000;
  return seconds < 60 ? `${seconds.toFixed(0)} s ago` : `${(seconds / 60).toFixed(0)} min ago`;
}

export function Dashboard() {
  const { session, logout } = useAuth();
  const live = useLiveSnapshot();
  const now = useNow(1000);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  // 3D is the default when the browser has WebGL (the probe does not download three.js);
  // otherwise the 2D map. The 3D chunk loads when the 3D view is first rendered.
  const [floorView, setFloorView] = useState<FloorViewMode>(() => (hasWebGL() ? '3d' : '2d'));

  const items = live.data?.items ?? [];
  const newestMs = newestSeenAtMs(items);
  const selected = items.find((robot) => robot.robot_id === selectedId) ?? null;
  const hasData = live.data !== undefined;

  return (
    <div className="app">
      <header className="topbar">
        <div className="topbar__brand">
          <span className="topbar__name">RoboFleet AI</span>
          <span className="topbar__site">warehouse-1</span>
          <span className="tag">Simulated fleet</span>
        </div>
        <dl className="topbar__freshness" aria-label="Data freshness">
          <div>
            <dt>Snapshot received</dt>
            <dd className="num">{hasData ? formatAge(now - live.dataUpdatedAt) : '—'}</dd>
          </div>
          <div>
            <dt>Sim clock (UTC)</dt>
            <dd className="num">
              {newestMs === null ? '—' : formatSimTime(new Date(newestMs).toISOString())}
            </dd>
          </div>
          <div>
            <dt>Polling</dt>
            <dd>every 1 s, paused in background tabs</dd>
          </div>
        </dl>
        <div className="topbar__user">
          {session !== null && (
            <span className="topbar__role" title={session.email}>
              {roleLabel(session.role)}
            </span>
          )}
          <button
            className="button"
            type="button"
            onClick={() => {
              logout();
            }}
          >
            Log out
          </button>
        </div>
      </header>

      {live.isError && (
        <p className="banner banner--error" role="alert">
          {liveErrorMessage(live.error)}{' '}
          {hasData
            ? `Showing the last snapshot, received ${formatAge(now - live.dataUpdatedAt)}. Retrying every second.`
            : 'Retrying every second.'}
        </p>
      )}

      <main className="layout">
        <div className="layout__main">
          <section className="panel" aria-labelledby="map-title">
            <div className="panel__head">
              <h2 id="map-title" className="panel__title">
                Floor map
              </h2>
              <FloorViewToggle mode={floorView} onChange={setFloorView} />
            </div>
            {hasData ? (
              <FloorView
                mode={floorView}
                items={items}
                newestMs={newestMs}
                selectedId={selectedId}
                onSelect={setSelectedId}
              />
            ) : (
              <p className="empty">{live.isError ? 'No live data yet.' : 'Loading the fleet…'}</p>
            )}
          </section>
          <section className="panel" aria-labelledby="fleet-title">
            <h2 id="fleet-title" className="panel__title">
              Fleet <span className="panel__count">{hasData ? items.length : ''}</span>
            </h2>
            {hasData && items.length === 0 && (
              <p className="empty">
                No robots are registered yet. Start the simulator to register the warehouse-1 fleet.
              </p>
            )}
            {items.length > 0 && (
              <FleetTable
                items={items}
                newestMs={newestMs}
                selectedId={selectedId}
                onSelect={setSelectedId}
              />
            )}
            <p className="table-note">
              Ages are measured on the simulator clock against the newest robot, not against your
              clock. A robot more than 5 s behind is flagged as possibly stale.
            </p>
          </section>
        </div>
        <aside className="layout__side" aria-label="Robot detail and assistant">
          <RobotDetail robot={selected} newestMs={newestMs} />
          <AssistantPanel />
        </aside>
      </main>
      <footer className="footer">
        Simulation only. This console shows simulated robots and is not a certified safety system.
      </footer>
    </div>
  );
}
