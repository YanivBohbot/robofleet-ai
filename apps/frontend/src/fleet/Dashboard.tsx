import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';

import { ApiError, NetworkError } from '../api/http';
import { ContractError } from '../api/types';
import { panelId, tabId, ViewTabs } from '../app/ViewTabs';
import {
  canCommandRobots,
  homeView,
  isReadOnlyRole,
  visibleViews,
  type ViewId,
} from '../app/views';
import { useAuth } from '../auth/AuthContext';
import { SafetyAlerts } from '../control/SafetyReports';
import { useSafetyCommands } from '../control/useSafetyCommands';
import { DiagnosticsView } from '../views/DiagnosticsView';
import { MaintenanceView } from '../views/MaintenanceView';
import { OperationsView } from '../views/OperationsView';
import { RegistryView } from '../views/RegistryView';
import { formatSimTime } from './format';
import { newestSeenAtMs, noRobotIsSending } from './freshness';
import { OverviewView, type FleetViewProps } from './OverviewView';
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

/** Two letters from the email's local part: "maintenance.lead" gives "ML", "admin" gives "AD". */
export function initials(email: string): string {
  const local = email.split('@')[0] ?? '';
  const words = local.split(/[._-]+/).filter((word) => word.length > 0);
  const letters =
    words.length >= 2 ? `${words[0]?.[0] ?? ''}${words[1]?.[0] ?? ''}` : local.slice(0, 2);
  return letters.toUpperCase() || '?';
}

function formatAge(ms: number): string {
  const seconds = Math.max(0, ms) / 1000;
  return seconds < 60 ? `${seconds.toFixed(0)} s ago` : `${(seconds / 60).toFixed(0)} min ago`;
}

interface ViewPanelProps {
  view: ViewId;
  /** False when the role has a single view: no tablist, so no tabpanel role either. */
  tabbed: boolean;
  hidden?: boolean;
  className: string;
  children: ReactNode;
}

function ViewPanel({ view, tabbed, hidden = false, className, children }: ViewPanelProps) {
  if (!tabbed) {
    return <div className={className}>{children}</div>;
  }
  return (
    <div
      id={panelId(view)}
      role="tabpanel"
      aria-labelledby={tabId(view)}
      className={className}
      hidden={hidden}
    >
      {children}
    </div>
  );
}

/**
 * The app shell: top bar (freshness, role, view tabs), the live-state banners (request error, no
 * telemetry) and the view of the selected tab. The live snapshot is polled once here and shared by
 * every view. Which tabs a role sees is presentation only (src/app/views.ts): the backend's RBAC is
 * the real enforcement.
 */
export function Dashboard() {
  const { session, logout } = useAuth();
  const role = session?.role ?? '';
  const live = useLiveSnapshot();
  const now = useNow(1000);
  const views = useMemo(() => visibleViews(role), [role]);
  const [selectedView, setView] = useState<ViewId>(() => homeView(role));
  // Never show a view the role does not have, whatever the state says.
  const view: ViewId = views.some((entry) => entry.id === selectedView) ? selectedView : 'overview';
  // Shared by every view: a robot picked in the overview is the one shown in diagnostics.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const safety = useSafetyCommands();
  // After a "Details" jump the button that was pressed is hidden with the overview: move the
  // focus to the tab of the view that opened, so keyboard users are not dropped on <body>.
  const focusTabAfterSwitch = useRef(false);
  useEffect(() => {
    if (focusTabAfterSwitch.current) {
      focusTabAfterSwitch.current = false;
      document.getElementById(tabId(selectedView))?.focus();
    }
  }, [selectedView]);
  const hasView = (id: ViewId) => views.some((entry) => entry.id === id);
  const openView = (id: ViewId) => {
    focusTabAfterSwitch.current = true;
    setView(id);
  };

  const items = useMemo(() => live.data?.items ?? [], [live.data]);
  const newestMs = newestSeenAtMs(items);
  const hasData = live.data !== undefined;
  const noTelemetry = noRobotIsSending(items);
  const tabbed = views.length > 1;
  const readOnly = isReadOnlyRole(role);
  const mountedPanels: ViewId[] = view === 'overview' ? ['overview'] : ['overview', view];

  const ageMs = now - live.dataUpdatedAt;
  const feed: { tone: 'ok' | 'warn' | 'critical' | 'neutral'; label: string } = !hasData
    ? { tone: 'neutral', label: live.isError ? 'No data' : 'Connecting' }
    : live.isError
      ? { tone: 'critical', label: 'Not updating' }
      : ageMs > DELAYED_AFTER_MS
        ? { tone: 'warn', label: 'Delayed' }
        : noTelemetry
          ? { tone: 'warn', label: 'No telemetry' }
          : { tone: 'ok', label: 'Live' };

  const fleet: FleetViewProps = {
    items,
    newestMs,
    hasData,
    isError: live.isError,
    selectedId,
    onSelect: setSelectedId,
  };

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <BrandMark />
          <span className="brand__text">
            <span className="brand__name">RoboFleet AI</span>
            <span className="brand__site" title="Site">
              warehouse-1
            </span>
          </span>
          <span className="tag tag--sim">Simulated fleet</span>
        </div>
        <div className="topbar__nav">
          {tabbed ? (
            <ViewTabs
              views={views}
              active={view}
              onChange={setView}
              mountedPanels={mountedPanels}
            />
          ) : (
            readOnly && (
              <span
                className="tag tag--readonly"
                title="This role can view the fleet but not change anything."
              >
                Read-only access
              </span>
            )
          )}
        </div>
        <div className="topbar__end">
          <dl className="topbar__freshness" aria-label="Data freshness">
            <div>
              <dt>Snapshot</dt>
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
          </dl>
          {session !== null && (
            <span className="user" title={session.email}>
              <span className="user__avatar" aria-hidden="true">
                {initials(session.email)}
              </span>
              <span className="user__role">{roleLabel(session.role)}</span>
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

      {/* Always in the page, and a fixed text: screen readers announce it once, not at every poll. */}
      <div role="status" className="telemetry-notice">
        {noTelemetry && !live.isError && (
          <p className="banner banner--warn">
            No robot is sending data. Positions and statuses may be out of date.
          </p>
        )}
      </div>

      {/* The Operations view shows them next to the stop button. */}
      {view !== 'operations' && (
        <SafetyAlerts reports={safety.reports} onDismiss={safety.dismiss} />
      )}

      <ViewPanel
        view="overview"
        tabbed={tabbed}
        hidden={view !== 'overview'}
        className="view view--overview"
      >
        <OverviewView
          {...fleet}
          active={view === 'overview'}
          receivedAtMs={live.dataUpdatedAt}
          onOpenMaintenance={
            hasView('maintenance')
              ? () => {
                  openView('maintenance');
                }
              : undefined
          }
          onOpenDiagnostics={
            hasView('diagnostics')
              ? (robotId: string) => {
                  setSelectedId(robotId);
                  openView('diagnostics');
                }
              : undefined
          }
        />
      </ViewPanel>
      {view !== 'overview' && (
        <ViewPanel view={view} tabbed className="view view--page">
          {view === 'operations' && (
            <OperationsView {...fleet} canCommand={canCommandRobots(role)} safety={safety} />
          )}
          {view === 'maintenance' && <MaintenanceView {...fleet} />}
          {view === 'diagnostics' && <DiagnosticsView {...fleet} />}
          {view === 'registry' && <RegistryView />}
        </ViewPanel>
      )}

      <footer className="footer">
        Simulation only. The robots are simulated, and this console, its emergency stop included, is
        not a certified safety system. The assistant is read-only and cannot command robots. The
        live state is polled every second, and polling pauses in background tabs.
      </footer>
    </div>
  );
}
