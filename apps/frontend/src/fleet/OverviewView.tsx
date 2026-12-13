import { useEffect, useMemo, useState } from 'react';

import type { RobotLiveState } from '../api/types';
import { AssistantPanel } from '../assistant/AssistantPanel';
import { hasWebGL } from '../fleet3d/webgl';
import { AlertsCard } from './AlertsCard';
import { BatteryChart } from './BatteryChart';
import { FLEET_FILTERS, filterCounts, filterFleet, type FleetFilter } from './fleetFilter';
import { FleetSummary } from './FleetSummary';
import { FleetTable } from './FleetTable';
import { FloorView, FloorViewToggle, type FloorViewMode } from './FloorView';
import { EMPTY_HISTORY, appendSample, sampleFromKpis, type SessionHistory } from './history';
import { computeFleetKpis } from './kpis';
import { RobotDetail } from './RobotDetail';

export interface FleetViewProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  hasData: boolean;
  isError: boolean;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
}

interface OverviewProps extends FleetViewProps {
  active: boolean;
  /** Browser time of the last successful poll (TanStack's dataUpdatedAt), 0 before the first. */
  receivedAtMs: number;
  /** Present only when the role has the Maintenance view. */
  onOpenMaintenance?: (() => void) | undefined;
  /** Opens Diagnostics on a robot; absent when the role lacks it (Details then selects). */
  onOpenDiagnostics?: ((robotId: string) => void) | undefined;
}

/**
 * The overview: the fleet summary (hero and tiles), the floor view, the fleet table and the robot
 * detail on the left; alerts, the session battery chart and the assistant on the right.
 * The shell keeps it mounted while another tab is shown (so the conversation, the 2D/3D choice and
 * the session history survive a tab switch), but `active` false unmounts the floor view, so a
 * hidden 3D canvas does not keep drawing.
 */
export function OverviewView({
  items,
  newestMs,
  hasData,
  isError,
  selectedId,
  onSelect,
  active,
  receivedAtMs,
  onOpenMaintenance,
  onOpenDiagnostics,
}: OverviewProps) {
  // 3D is the default when the browser has WebGL (the probe does not download three.js);
  // otherwise the 2D map. The 3D chunk loads when the 3D view is first rendered.
  const [floorView, setFloorView] = useState<FloorViewMode>(() => (hasWebGL() ? '3d' : '2d'));
  const [filter, setFilter] = useState<FleetFilter>('all');
  const [history, setHistory] = useState<SessionHistory>(EMPTY_HISTORY);
  const selected = items.find((robot) => robot.robot_id === selectedId) ?? null;
  const kpis = useMemo(
    () => (hasData ? computeFleetKpis(items, newestMs) : null),
    [hasData, items, newestMs],
  );
  const counts = useMemo(() => filterCounts(items, newestMs), [items, newestMs]);
  const shown = useMemo(() => filterFleet(items, filter, newestMs), [items, filter, newestMs]);

  // One sample per successful poll. appendSample ignores a sample that is not newer, so
  // StrictMode's double effect in dev cannot duplicate a point.
  useEffect(() => {
    if (kpis === null || receivedAtMs <= 0) {
      return;
    }
    setHistory((previous) => appendSample(previous, sampleFromKpis(kpis, receivedAtMs)));
  }, [kpis, receivedAtMs]);

  return (
    <main className="overview">
      <FleetSummary kpis={kpis} history={history} onSelect={onSelect} />

      <div className="overview__main">
        <section className="card panel--floor" aria-labelledby="map-title">
          <div className="panel__head">
            <h2 id="map-title" className="panel__title">
              Floor map
            </h2>
            <FloorViewToggle mode={floorView} onChange={setFloorView} />
          </div>
          {!active ? null : hasData ? (
            <FloorView
              mode={floorView}
              items={items}
              newestMs={newestMs}
              selectedId={selectedId}
              onSelect={onSelect}
            />
          ) : (
            <p className="empty floor-empty">
              {isError ? 'No live data yet.' : 'Loading the fleet…'}
            </p>
          )}
        </section>

        <section className="card panel--fleet" aria-labelledby="fleet-title">
          <div className="panel__head">
            <h2 id="fleet-title" className="panel__title">
              Fleet <span className="panel__count">{hasData ? items.length : ''}</span>
            </h2>
            <div className="pills" role="group" aria-label="Filter robots">
              {FLEET_FILTERS.map((entry) => (
                <button
                  key={entry.id}
                  type="button"
                  className="pill"
                  aria-pressed={filter === entry.id}
                  onClick={() => {
                    setFilter(entry.id);
                  }}
                >
                  {entry.label}
                  <span className="pill__count num">{counts[entry.id]}</span>
                </button>
              ))}
            </div>
          </div>
          <p className="table-note">
            Ages use the simulator clock, measured against the newest robot. More than 5 s behind is
            flagged as possibly stale.
          </p>
          {hasData && items.length === 0 && (
            <p className="empty">
              No robots are registered yet. Start the simulator to register the warehouse-1 fleet.
            </p>
          )}
          {items.length > 0 && shown.length === 0 && (
            <p className="empty">No robot matches this filter right now.</p>
          )}
          {shown.length > 0 && (
            <FleetTable
              items={shown}
              newestMs={newestMs}
              selectedId={selectedId}
              onSelect={onSelect}
              onDetails={onOpenDiagnostics ?? onSelect}
            />
          )}
        </section>

        <RobotDetail robot={selected} newestMs={newestMs} />
      </div>

      <aside className="overview__side" aria-label="Alerts, battery trend and assistant">
        <AlertsCard
          items={items}
          newestMs={newestMs}
          hasData={hasData}
          onOpenMaintenance={onOpenMaintenance}
        />
        <BatteryChart samples={history.samples} />
        <AssistantPanel />
      </aside>
    </main>
  );
}
