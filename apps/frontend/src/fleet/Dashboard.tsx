import { useMemo, useState } from 'react';

import { ApiError, NetworkError } from '../api/http';
import { ContractError } from '../api/types';
import { AssistantPanel } from '../assistant/AssistantPanel';
import { useAuth } from '../auth/AuthContext';
import { hasWebGL } from '../fleet3d/webgl';
import { FleetTable } from './FleetTable';
import { FloorView, FloorViewToggle, type FloorViewMode } from './FloorView';
import { formatSimTime } from './format';
import { computeFleetKpis } from './kpis';
import { KpiStrip } from './KpiStrip';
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

/** A snapshot older than this (browser clock) is shown as delayed. Polling is every 1 s. */
const DELAYED_AFTER_MS = 3000;

function BrandMark() {
  return (
    <svg className="brand__mark" viewBox="0 0 28 28" aria-hidden="true" focusable="false">
      <rect width="28" height="28" rx="7" className="brand__tile" />
      <circle cx="14" cy="14" r="6.5" className="brand__robot" />
      <path d="M14 5.5 L19 11.5 L14 9.6 L9 11.5 Z" className="brand__robot" />
    </svg>
  );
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

  const items = useMemo(() => live.data?.items ?? [], [live.data]);
  const newestMs = newestSeenAtMs(items);
  const selected = items.find((robot) => robot.robot_id === selectedId) ?? null;
  const hasData = live.data !== undefined;
  const kpis = useMemo(
    () => (hasData ? computeFleetKpis(items, newestMs) : null),
    [hasData, items, newestMs],
  );

  const ageMs = now - live.dataUpdatedAt;
  const feed: { tone: 'ok' | 'warn' | 'critical' | 'neutral'; label: string } = !hasData
    ? { tone: 'neutral', label: live.isError ? 'No data' : 'Connecting' }
    : live.isError
      ? { tone: 'critical', label: 'Not updating' }
      : ageMs > DELAYED_AFTER_MS
        ? { tone: 'warn', label: 'Delayed' }
        : { tone: 'ok', label: 'Live' };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <BrandMark />
          <span className="brand__name">RoboFleet AI</span>
          <span className="brand__site" title="Site">
            warehouse-1
          </span>
          <span className="tag tag--sim">Simulated fleet</span>
        </div>
        <dl className="topbar__freshness" aria-label="Data freshness">
          <div>
            <dt>Snapshot received</dt>
            <dd>
              <span className={`feed feed--${feed.tone}`}>{feed.label}</span>{' '}
              <span className="num">{hasData ? formatAge(ageMs) : '—'}</span>
            </dd>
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
            className="button button--quiet"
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
            ? `Showing the last snapshot, received ${formatAge(ageMs)}. Retrying every second.`
            : 'Retrying every second.'}
        </p>
      )}

      <KpiStrip kpis={kpis} onSelect={setSelectedId} />

      <main className="layout">
        <div className="layout__main">
          <section className="panel panel--floor" aria-labelledby="map-title">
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
              <p className="empty floor-empty">
                {live.isError ? 'No live data yet.' : 'Loading the fleet…'}
              </p>
            )}
          </section>
          <section className="panel panel--fleet" aria-labelledby="fleet-title">
            <div className="panel__head">
              <h2 id="fleet-title" className="panel__title">
                Fleet <span className="panel__count">{hasData ? items.length : ''}</span>
              </h2>
              <p className="table-note">
                Ages use the simulator clock, measured against the newest robot. More than 5 s
                behind is flagged as possibly stale.
              </p>
            </div>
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
          </section>
        </div>
        <aside className="layout__side" aria-label="Robot detail and assistant">
          <RobotDetail robot={selected} newestMs={newestMs} />
          <AssistantPanel />
        </aside>
      </main>
      <footer className="footer">
        Simulation only. This console shows simulated robots and is not a certified safety system.
        The assistant is read-only and cannot command robots.
      </footer>
    </div>
  );
}
