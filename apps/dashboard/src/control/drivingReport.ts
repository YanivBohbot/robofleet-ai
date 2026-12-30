import { useSyncExternalStore } from 'react';

import type { Velocity } from '../api/manualControl';
import type { Pose } from '../api/types';
import type { RobotStatus } from './robotStatus';

/** What the page knows of the driven robot, from its last report. */
export interface DrivingReport {
  status: RobotStatus;
  /** Null when there is no recent one. */
  pose: Pose | null;
  velocity: Velocity | null;
}

const NO_REPORT: DrivingReport = { status: 'waiting', pose: null, velocity: null };

/**
 * It changes 10 times per second, so it is not React state: that would render the whole view each
 * time, and a busy page sends its orders too late. Only the components that show it subscribe.
 */
export interface DrivingReportStore {
  get: () => DrivingReport;
  set: (report: DrivingReport) => void;
  subscribe: (onChange: () => void) => () => void;
}

export function createDrivingReportStore(): DrivingReportStore {
  const listeners = new Set<() => void>();
  let current = NO_REPORT;
  return {
    get: () => current,
    set: (report) => {
      // The same object for the same place: a robot that stands still is not drawn again.
      const pose = isSamePose(current.pose, report.pose) ? current.pose : report.pose;
      current = { ...report, pose };
      listeners.forEach((onChange) => {
        onChange();
      });
    },
    subscribe: (onChange) => {
      listeners.add(onChange);
      return () => {
        listeners.delete(onChange);
      };
    },
  };
}

function isSamePose(a: Pose | null, b: Pose | null): boolean {
  return a?.x_m === b?.x_m && a?.y_m === b?.y_m && a?.yaw_rad === b?.yaw_rad;
}

/**
 * One value of the report. The component renders again only when this value changes, so `select`
 * returns a string, a number, or an object of the store. Null without a store.
 */
export function useDrivingReport<T>(
  store: DrivingReportStore | undefined,
  select: (report: DrivingReport) => T,
): T | null {
  return useSyncExternalStore(store?.subscribe ?? neverChanges, () =>
    store === undefined ? null : select(store.get()),
  );
}

function neverChanges() {
  return () => undefined;
}
