import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { snapshotFixture } from '../test/fixtures';
import { FleetTable } from './FleetTable';
import { newestSeenAtMs } from '../fleet/freshness';

function renderTable(onSelect = vi.fn()) {
  const { items } = snapshotFixture();
  render(
    <FleetTable
      items={items}
      newestMs={newestSeenAtMs(items)}
      selectedId="rbt-sim-amr-0004"
      onSelect={onSelect}
    />,
  );
  return onSelect;
}

function row(robotId: string): HTMLElement {
  const cell = screen.getByRole('rowheader', { name: robotId });
  const tr = cell.closest('tr');
  if (tr === null) {
    throw new Error(`no row for ${robotId}`);
  }
  return tr;
}

describe('FleetTable', () => {
  it('renders one row per robot of the snapshot', () => {
    renderTable();
    const table = screen.getByRole('table', { name: 'Fleet' });
    // 1 header row + 5 robots
    expect(within(table).getAllByRole('row')).toHaveLength(6);
  });

  it('shows connectivity, status, battery, temperature and the sim-clock age', () => {
    renderTable();
    const first = within(row('rbt-sim-amr-0001'));
    first.getByText('Online');
    first.getByText('Moving');
    first.getByText('87 %');
    first.getByText('31.3 °C');
    first.getByText('08:02:10.0');
    first.getByText('newest');
  });

  it('shows a low, charging battery and an unknown temperature', () => {
    renderTable();
    const second = within(row('rbt-sim-amr-0002'));
    second.getByText('12 %');
    second.getByText('charging');
    second.getByText('(low)', { exact: false });
    // Unknown temperature and no mission.
    expect(second.getAllByText('—')).toHaveLength(2);
    second.getByText('2.5 s behind');
    expect(second.queryByText('Possibly stale')).toBeNull();
  });

  it('flags a robot more than 5 s behind the newest one as possibly stale', () => {
    renderTable();
    const third = within(row('rbt-sim-amr-0003'));
    third.getByText('8.0 s behind');
    third.getByText('Possibly stale');
  });

  it('shows mission progress and a robot that never reported', () => {
    renderTable();
    const fourth = within(row('rbt-sim-amr-0004'));
    fourth.getByText('45 %');
    fourth.getByText('msn-0042');
    const fifth = within(row('rbt-sim-amr-0005'));
    fifth.getByText('Unknown', { selector: '.badge' });
    fifth.getByText('no data');
  });

  it('marks the selected robot and reports clicks', () => {
    const onSelect = renderTable();
    expect(row('rbt-sim-amr-0004').className).toContain('is-selected');
    const button = screen.getByRole('button', { name: 'rbt-sim-amr-0002' });
    expect(button.getAttribute('aria-pressed')).toBe('false');
    fireEvent.click(button);
    expect(onSelect).toHaveBeenCalledWith('rbt-sim-amr-0002');
  });
});
