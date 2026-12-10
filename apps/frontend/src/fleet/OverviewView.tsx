import { useMemo, useState } from 'react';

import type { RobotLiveState } from '../api/types';
import { AssistantPanel } from '../assistant/AssistantPanel';
import { hasWebGL } from '../fleet3d/webgl';
import { FleetTable } from './FleetTable';
import { FloorView, FloorViewToggle, type FloorViewMode } from './FloorView';
import { computeFleetKpis } from './kpis';
import { KpiStrip } from './KpiStrip';
import { RobotDetail } from './RobotDetail';

export interface FleetViewProps {
  items: readonly RobotLiveState[];
  newestMs: number | null;
  hasData: boolean;
  isError: boolean;
  selectedId: string | null;
  onSelect: (robotId: string) => void;
}

/**
 * The original dashboard: KPI strip, floor view, fleet table, robot detail and the assistant.
 * The shell keeps it mounted while another tab is shown (so the conversation and the 2D/3D choice
 * survive a tab switch), but `active` false unmounts the floor view, so a hidden 3D canvas does
 * not keep drawing.
 */
export function OverviewView({
  items,
  newestMs,
  hasData,
  isError,
  selectedId,
  onSelect,
  active,
}: FleetViewProps & { active: boolean }) {
  // 3D is the default when the browser has WebGL (the probe does not download three.js);
  // otherwise the 2D map. The 3D chunk loads when the 3D view is first rendered.
  const [floorView, setFloorView] = useState<FloorViewMode>(() => (hasWebGL() ? '3d' : '2d'));
  const selected = items.find((robot) => robot.robot_id === selectedId) ?? null;
  const kpis = useMemo(
    () => (hasData ? computeFleetKpis(items, newestMs) : null),
    [hasData, items, newestMs],
  );

  return (
    <>
      <KpiStrip kpis={kpis} onSelect={onSelect} />

      <main className="layout">
        <div className="layout__main">
          <section className="panel panel--floor" aria-labelledby="map-title">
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
                onSelect={onSelect}
              />
            )}
          </section>
        </div>
        <aside className="layout__side" aria-label="Robot detail and assistant">
          <RobotDetail robot={selected} newestMs={newestMs} />
          <AssistantPanel />
        </aside>
      </main>
    </>
  );
}
