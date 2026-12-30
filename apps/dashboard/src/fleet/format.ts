import type { Connectivity, OperationalStatus } from '../api/types';

/** Display-only conversions. The data stays in SI units (metres, radians, °C) everywhere else. */

export const NO_VALUE = '—';

export function formatPercent(value: number | null, digits = 0): string {
  return value === null ? NO_VALUE : `${value.toFixed(digits)} %`;
}

export function formatTemperature(celsius: number | null): string {
  return celsius === null ? NO_VALUE : `${celsius.toFixed(1)} °C`;
}

export function formatMetres(metres: number): string {
  return `${metres.toFixed(2)} m`;
}

/** Radians, with degrees for reading: "1.571 rad (90°)". */
export function formatYaw(radians: number): string {
  const degrees = (radians * 180) / Math.PI;
  return `${radians.toFixed(3)} rad (${degrees.toFixed(0)}°)`;
}

/**
 * Time of day on the simulated clock, in UTC with tenths: "08:12:31.5". The date is dropped on
 * purpose: it is the scenario epoch (2026-01-01), not today.
 */
export function formatSimTime(value: string | null): string {
  if (value === null) {
    return NO_VALUE;
  }
  const ms = Date.parse(value);
  if (Number.isNaN(ms)) {
    return NO_VALUE;
  }
  const date = new Date(ms);
  const pad = (n: number) => String(n).padStart(2, '0');
  const tenths = Math.floor(date.getUTCMilliseconds() / 100);
  return `${pad(date.getUTCHours())}:${pad(date.getUTCMinutes())}:${pad(date.getUTCSeconds())}.${String(tenths)}`;
}

/** The number at the end of a robot id: "rbt-sim-amr-0003" -> 3. */
function robotNumber(robotId: string): number | null {
  const last = robotId.split('-').at(-1) ?? '';
  return /^\d+$/.test(last) ? Number(last) : null;
}

/** "rbt-sim-amr-0003" -> "R3": the label drawn on the map. Falls back to the last 4 characters. */
export function shortRobotId(robotId: string): string {
  const number = robotNumber(robotId);
  return number === null ? robotId.slice(-4) : `R${String(number)}`;
}

/** "rbt-sim-amr-0003" -> "Robot 3", for sentences and buttons. Falls back to the full id. */
export function robotName(robotId: string): string {
  const number = robotNumber(robotId);
  return number === null ? robotId : `Robot ${String(number)}`;
}

/** The first block of a mission id (a UUID): the whole id does not fit in a table. */
export function shortMissionId(missionId: string): string {
  return missionId.slice(0, 8);
}

const TIME_OF_DAY = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit' });
const DAY = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short' });

/** A backend time (wall clock, never the simulated clock) in local time: "09:41". */
export function formatWallTime(value: string, now: Date = new Date()): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return NO_VALUE;
  }
  const time = TIME_OF_DAY.format(date);
  return date.toDateString() === now.toDateString() ? time : `${DAY.format(date)}, ${time}`;
}

const STATUS_LABELS: Record<OperationalStatus, string> = {
  IDLE: 'Idle',
  MOVING: 'Moving',
  EXECUTING_MISSION: 'On mission',
  CHARGING: 'Charging',
  ERROR: 'Error',
  EMERGENCY_STOPPED: 'E-stopped',
  MAINTENANCE: 'Maintenance',
};

export function statusLabel(status: OperationalStatus | null): string {
  return status === null ? 'Unknown' : STATUS_LABELS[status];
}

const CONNECTIVITY_LABELS: Record<Connectivity, string> = {
  UNKNOWN: 'Unknown',
  ONLINE: 'Online',
  STALE: 'Stale',
  OFFLINE: 'Offline',
};

export function connectivityLabel(connectivity: Connectivity): string {
  return CONNECTIVITY_LABELS[connectivity];
}

/** Tone of a status, for colour. Always shown next to the text label, never alone. */
export type Tone = 'active' | 'ok' | 'warn' | 'critical' | 'neutral';

export function statusTone(status: OperationalStatus | null): Tone {
  switch (status) {
    case 'MOVING':
    case 'EXECUTING_MISSION':
      return 'active';
    case 'CHARGING':
      return 'ok';
    case 'MAINTENANCE':
      return 'warn';
    case 'ERROR':
    case 'EMERGENCY_STOPPED':
      return 'critical';
    case 'IDLE':
    case null:
      return 'neutral';
  }
}

export function connectivityTone(connectivity: Connectivity): Tone {
  switch (connectivity) {
    case 'ONLINE':
      return 'ok';
    case 'STALE':
      return 'warn';
    case 'OFFLINE':
      return 'critical';
    case 'UNKNOWN':
      return 'neutral';
  }
}

/** Battery below this is shown as low (display hint only, not a robot rule). */
export const LOW_BATTERY_PERCENT = 20;
