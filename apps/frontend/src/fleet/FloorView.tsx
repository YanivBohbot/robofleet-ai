import { Component, Suspense, lazy, useMemo, type ReactNode } from 'react';

import type { Warehouse3DProps } from '../fleet3d/Warehouse3D';
import { hasWebGL } from '../fleet3d/webgl';
import { WarehouseMap, type WarehouseMapProps } from './WarehouseMap';

/** three.js and the scene load only when the 3D view is first shown (own chunk). */
const Warehouse3D = lazy(() => import('../fleet3d/Warehouse3D'));

export type FloorViewMode = '2d' | '3d';

const MODES: readonly { mode: FloorViewMode; label: string }[] = [
  { mode: '2d', label: '2D map' },
  { mode: '3d', label: '3D view' },
];

export function FloorViewToggle({
  mode,
  onChange,
}: {
  mode: FloorViewMode;
  onChange: (mode: FloorViewMode) => void;
}) {
  return (
    <div className="segmented" role="group" aria-label="Floor view">
      {MODES.map((entry) => (
        <button
          key={entry.mode}
          type="button"
          className="segmented__button"
          aria-pressed={mode === entry.mode}
          onClick={() => {
            onChange(entry.mode);
          }}
        >
          {entry.label}
        </button>
      ))}
    </div>
  );
}

interface BoundaryProps {
  fallback: ReactNode;
  children: ReactNode;
}

/** Catches a failed chunk download or a WebGL context that cannot be created. */
class ViewErrorBoundary extends Component<BoundaryProps, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError(): { failed: boolean } {
    return { failed: true };
  }

  override render() {
    return this.state.failed ? this.props.fallback : this.props.children;
  }
}

function MapWithNotice({ notice, ...props }: WarehouseMapProps & { notice: string }) {
  return (
    <>
      <p className="notice" role="status">
        {notice}
      </p>
      <WarehouseMap {...props} />
    </>
  );
}

/** The floor in the chosen view. The 2D map is the fallback whenever 3D cannot run. */
export function FloorView({
  mode,
  canFollow = false,
  onContextLost,
  ...props
}: Warehouse3DProps & { mode: FloorViewMode }) {
  // Probed once per switch to 3D (the probe context is released at once).
  const webgl = useMemo(() => mode === '3d' && hasWebGL(), [mode]);

  if (mode === '2d') {
    return <WarehouseMap {...props} />;
  }
  if (!webgl) {
    return (
      <MapWithNotice
        {...props}
        notice="The 3D view needs WebGL, which this browser does not provide. Showing the 2D map."
      />
    );
  }
  return (
    <ViewErrorBoundary
      fallback={
        <MapWithNotice {...props} notice="The 3D view could not start. Showing the 2D map." />
      }
    >
      <Suspense fallback={<p className="empty scene-loading">Loading the 3D view…</p>}>
        <Warehouse3D {...props} canFollow={canFollow} onContextLost={onContextLost} />
      </Suspense>
    </ViewErrorBoundary>
  );
}
