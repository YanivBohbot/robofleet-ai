import { fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { OverviewView } from './OverviewView';

/** The hidden Overview must cost almost nothing: it shares the page with the driving. */

const renders = vi.hoisted(() => [] as string[]);

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: () => false }));
vi.mock('../assistant/AssistantPanel', () => ({ AssistantPanel: () => null }));
vi.mock('../overview/FleetTable', () => ({
  FleetTable: () => {
    renders.push('table');
    return <p>Fleet table</p>;
  },
}));
vi.mock('../overview/BatteryChart', () => ({
  BatteryChart: ({ samples }: { samples: readonly unknown[] }) => {
    renders.push('chart');
    return <p>{samples.length} samples</p>;
  },
}));

function overview(poll: number, active: boolean) {
  const items = snapshotFixture().items; // A new array, as at each poll.
  return (
    <OverviewView
      items={items}
      newestMs={Date.parse('2026-01-01T08:02:10.000Z')}
      hasData
      isError={false}
      selectedId={null}
      onSelect={() => undefined}
      active={active}
      receivedAtMs={1_000_000 + poll * 1000}
    />
  );
}

beforeEach(() => {
  renders.length = 0;
});
afterEach(() => {
  renders.length = 0;
});

it('is not drawn again by a poll while hidden, and has all the samples when it is shown', () => {
  const { rerender } = render(overview(1, true));
  screen.getByText('1 samples');
  fireEvent.click(screen.getByRole('button', { name: /^Moving/ }));

  rerender(overview(2, false));
  // Hiding it takes the floor view out of the page.
  expect(screen.queryByRole('group', { name: /Warehouse floor map/ })).toBeNull();
  renders.length = 0;
  for (let poll = 3; poll <= 10; poll += 1) {
    rerender(overview(poll, false));
  }
  expect(renders).toEqual([]);

  rerender(overview(11, true));
  screen.getByText('11 samples');
  screen.getByRole('group', { name: /Warehouse floor map/ });
  expect(screen.getByRole('button', { name: /^Moving/ }).getAttribute('aria-pressed')).toBe('true');
});
