import { QueryClientProvider } from '@tanstack/react-query';
import { fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { createQueryClient } from '../App';
import type { DriveOrder } from '../api/manualControl';
import { AuthProvider } from '../auth/AuthContext';
import { advance, drivingState, reportOf } from '../test/driving';
import {
  DRIVE_1,
  ROBOT_1,
  button,
  driveStatus,
  drivePanel,
  drivingRoutes,
  keyDown,
} from '../test/drivingApp';
import { jsonBody, jsonResponse, snapshotFixture, stubFetch } from '../test/fixtures';
import { OperationsView } from '../views/OperationsView';

/** The name of each component at each of its renders, the real component being called inside. */
const renders = vi.hoisted(() => [] as string[]);

vi.mock('../missions/MissionList', async (importOriginal) => {
  const original = await importOriginal<typeof import('../missions/MissionList')>();
  const MissionList: typeof original.MissionList = (props) => {
    renders.push('missions');
    return original.MissionList(props);
  };
  return { ...original, MissionList };
});

vi.mock('../operations/ActivityTable', async (importOriginal) => {
  const original = await importOriginal<typeof import('../operations/ActivityTable')>();
  const ActivityTable: typeof original.ActivityTable = (props) => {
    renders.push('table');
    return original.ActivityTable(props);
  };
  return { ...original, ActivityTable };
});

vi.mock('../floorMap/RobotMarker', async (importOriginal) => {
  const original = await importOriginal<typeof import('../floorMap/RobotMarker')>();
  const RobotMarker: typeof original.RobotMarker = (props) => {
    renders.push(`marker ${props.robot.robot_id}`);
    return original.RobotMarker(props);
  };
  return { ...original, RobotMarker };
});

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

it('a drive answer renders only the marker of the driven robot, and only when it moved', async () => {
  let x_m = 12;
  const routes = drivingRoutes({
    [DRIVE_1]: (init) => {
      const report = reportOf(jsonBody(init) as DriveOrder);
      x_m += (report.velocity?.linear_x_mps ?? 0) / 10;
      return jsonResponse(200, { ...report, pose: { ...drivingState().pose, x_m } });
    },
  });
  stubFetch((url, init) => routes[url]?.(init) ?? jsonResponse(200, { items: [] }));
  render(
    <QueryClientProvider client={createQueryClient()}>
      <AuthProvider>
        <OperationsView
          items={snapshotFixture().items}
          newestMs={null}
          hasData
          isError={false}
          selectedId={ROBOT_1}
          onSelect={() => undefined}
          canCommand
          safety={{ reports: [], send: () => undefined, dismiss: () => undefined }}
        />
      </AuthProvider>
    </QueryClientProvider>,
  );
  await advance(0);
  // The counters work.
  expect(new Set(renders)).toContain('missions');
  expect(new Set(renders)).toContain('table');
  expect(new Set(renders)).toContain('marker rbt-sim-amr-0002');

  fireEvent.click(button('Take control'));
  await advance(200);
  expect(driveStatus()).toContain('Standing still');
  renders.length = 0;
  await advance(500);
  expect(renders).toEqual([]);

  const marker = () =>
    document.querySelector(`[data-robot-id="${ROBOT_1}"] .robot__body`)?.getAttribute('cx');
  const start = marker();
  keyDown('ArrowUp');
  await advance(500);
  expect(drivePanel().textContent).toContain('0.60 m/s');
  expect(marker()).not.toBe(start);
  expect(renders.length).toBeGreaterThanOrEqual(5);
  expect(new Set(renders)).toEqual(new Set([`marker ${ROBOT_1}`]));
});
