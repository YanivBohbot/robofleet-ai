import { useRef, type KeyboardEvent } from 'react';

import type { ViewId, ViewInfo } from './views';

export function tabId(view: ViewId): string {
  return `view-tab-${view}`;
}

export function panelId(view: ViewId): string {
  return `view-panel-${view}`;
}

interface ViewTabsProps {
  views: readonly ViewInfo[];
  active: ViewId;
  onChange: (view: ViewId) => void;
  /** Views whose tab panel is in the DOM (aria-controls must point to an existing element). */
  mountedPanels: readonly ViewId[];
}

/**
 * WAI-ARIA tabs with automatic activation: a roving tabindex (Tab enters and leaves the list on
 * the selected tab), Left/Right move and select, Home/End go to the first and last tab.
 */
export function ViewTabs({ views, active, onChange, mountedPanels }: ViewTabsProps) {
  const refs = useRef(new Map<ViewId, HTMLButtonElement>());

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, index: number) {
    let next: number;
    switch (event.key) {
      case 'ArrowRight':
        next = (index + 1) % views.length;
        break;
      case 'ArrowLeft':
        next = (index - 1 + views.length) % views.length;
        break;
      case 'Home':
        next = 0;
        break;
      case 'End':
        next = views.length - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const target = views[next];
    if (target !== undefined) {
      onChange(target.id);
      refs.current.get(target.id)?.focus();
    }
  }

  return (
    <div className="tabs" role="tablist" aria-label="Views">
      {views.map((view, index) => {
        const selected = view.id === active;
        return (
          <button
            key={view.id}
            ref={(node) => {
              if (node === null) {
                refs.current.delete(view.id);
              } else {
                refs.current.set(view.id, node);
              }
            }}
            id={tabId(view.id)}
            type="button"
            role="tab"
            className="tabs__tab"
            aria-selected={selected}
            aria-controls={mountedPanels.includes(view.id) ? panelId(view.id) : undefined}
            tabIndex={selected ? 0 : -1}
            onClick={() => {
              onChange(view.id);
            }}
            onKeyDown={(event) => {
              onKeyDown(event, index);
            }}
          >
            {view.label}
          </button>
        );
      })}
    </div>
  );
}
