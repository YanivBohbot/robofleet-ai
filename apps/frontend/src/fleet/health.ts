import type { RobotLiveState } from '../api/types';
import { formatLag, isPossiblyStale, lagSeconds } from './freshness';

/**
 * Maintenance watchlist thresholds. They are DISPLAY thresholds chosen for the simulated
 * warehouse-1 fleet, to sort what a maintenance engineer should look at first. They are not robot
 * limits and not safety limits: the simulated safety controller (inside the simulator) owns those.
 *
 * The overview's table and KPI strip keep their own "low battery" hint (LOW_BATTERY_PERCENT = 20 %
 * in format.ts); the watchlist uses the two levels below.
 */
export const BATTERY_CRITICAL_PERCENT = 15;
export const BATTERY_LOW_PERCENT = 30;
export const TEMPERATURE_WARN_C = 45;
export const TEMPERATURE_CRITICAL_C = 60;

export type Severity = 'critical' | 'warning';

export const SEVERITY_LABELS: Record<Severity, string> = {
  critical: 'Critical',
  warning: 'Warning',
};

/** What a reason is about, so a view can pick an icon without reading the text. */
export type ReasonKind = 'status' | 'connectivity' | 'data' | 'battery' | 'temperature';

export interface HealthReason {
  severity: Severity;
  kind: ReasonKind;
  /** Plain words, shown as is. */
  text: string;
}

export interface WatchlistEntry {
  robot_id: string;
  /** The worst severity of its reasons. */
  severity: Severity;
  reasons: HealthReason[];
}

function worst(reasons: readonly HealthReason[]): Severity {
  return reasons.some((reason) => reason.severity === 'critical') ? 'critical' : 'warning';
}

/** One decimal, so 29.9 % never reads as "30 % (under 30 %)". */
function percent(value: number): string {
  return `${value.toFixed(1)} %`;
}

function threshold(value: number): string {
  return `${String(value)} %`;
}

/**
 * Why one robot needs attention, worst first. Rules:
 * - status ERROR or EMERGENCY_STOPPED: critical; MAINTENANCE: warning.
 * - connectivity OFFLINE: critical; STALE: warning; UNKNOWN (never reported): warning.
 * - more than 5 s behind the newest robot (sim clock): warning, "possibly stale".
 * - battery under 15 %: critical, under 30 %: warning. A robot that is charging is one level
 *   lower: critical becomes a warning, and a low battery is not listed (charging is the fix).
 * - temperature at or above 60 °C: critical, at or above 45 °C: warning.
 */
export function healthReasons(robot: RobotLiveState, newestMs: number | null): HealthReason[] {
  const reasons: HealthReason[] = [];

  switch (robot.operational_status) {
    case 'ERROR':
      reasons.push({ severity: 'critical', kind: 'status', text: 'Status is Error.' });
      break;
    case 'EMERGENCY_STOPPED':
      reasons.push({ severity: 'critical', kind: 'status', text: 'Status is E-stopped.' });
      break;
    case 'MAINTENANCE':
      reasons.push({ severity: 'warning', kind: 'status', text: 'Status is Maintenance.' });
      break;
    default:
      break;
  }

  switch (robot.connectivity) {
    case 'OFFLINE':
      reasons.push({ severity: 'critical', kind: 'connectivity', text: 'Offline.' });
      break;
    case 'STALE':
      reasons.push({ severity: 'warning', kind: 'connectivity', text: 'Connectivity is stale.' });
      break;
    case 'UNKNOWN':
      reasons.push({
        severity: 'warning',
        kind: 'connectivity',
        text: 'No live data: the robot never reported.',
      });
      break;
    case 'ONLINE':
      break;
  }

  const lag = lagSeconds(robot, newestMs);
  if (isPossiblyStale(lag)) {
    reasons.push({
      severity: 'warning',
      kind: 'data',
      text: `Possibly stale: ${formatLag(lag)} the newest robot.`,
    });
  }

  const battery = robot.battery_percentage;
  const charging = robot.charging === true;
  if (battery !== null) {
    if (battery < BATTERY_CRITICAL_PERCENT) {
      reasons.push(
        charging
          ? {
              severity: 'warning',
              kind: 'battery',
              text: `Battery critical at ${percent(battery)} (under ${threshold(BATTERY_CRITICAL_PERCENT)}), charging.`,
            }
          : {
              severity: 'critical',
              kind: 'battery',
              text: `Battery critical at ${percent(battery)} (under ${threshold(BATTERY_CRITICAL_PERCENT)}), not charging.`,
            },
      );
    } else if (battery < BATTERY_LOW_PERCENT && !charging) {
      reasons.push({
        severity: 'warning',
        kind: 'battery',
        text: `Battery low at ${percent(battery)} (under ${threshold(BATTERY_LOW_PERCENT)}), not charging.`,
      });
    }
  }

  const temperature = robot.temperature_c;
  if (temperature !== null) {
    if (temperature >= TEMPERATURE_CRITICAL_C) {
      reasons.push({
        severity: 'critical',
        kind: 'temperature',
        text: `Temperature ${temperature.toFixed(1)} °C (${String(TEMPERATURE_CRITICAL_C)} °C or more).`,
      });
    } else if (temperature >= TEMPERATURE_WARN_C) {
      reasons.push({
        severity: 'warning',
        kind: 'temperature',
        text: `Temperature ${temperature.toFixed(1)} °C (${String(TEMPERATURE_WARN_C)} °C or more).`,
      });
    }
  }

  // Worst first; the push order above breaks ties (status, link, data age, battery, heat).
  return reasons.sort(
    (a, b) => Number(b.severity === 'critical') - Number(a.severity === 'critical'),
  );
}

/**
 * The robots that need attention: critical before warning, then more reasons first, then by
 * robot id. Robots with no reason are left out.
 */
export function computeWatchlist(
  items: readonly RobotLiveState[],
  newestMs: number | null,
): WatchlistEntry[] {
  const entries: WatchlistEntry[] = [];
  for (const robot of items) {
    const reasons = healthReasons(robot, newestMs);
    if (reasons.length > 0) {
      entries.push({ robot_id: robot.robot_id, severity: worst(reasons), reasons });
    }
  }
  return entries.sort(
    (a, b) =>
      Number(b.severity === 'critical') - Number(a.severity === 'critical') ||
      b.reasons.length - a.reasons.length ||
      a.robot_id.localeCompare(b.robot_id),
  );
}

/** Robots by battery, lowest first; robots without a battery value last (by id). */
export function byBattery(items: readonly RobotLiveState[]): RobotLiveState[] {
  return [...items].sort((a, b) => {
    const left = a.battery_percentage;
    const right = b.battery_percentage;
    if (left === null || right === null) {
      return Number(left === null) - Number(right === null) || a.robot_id.localeCompare(b.robot_id);
    }
    return left - right || a.robot_id.localeCompare(b.robot_id);
  });
}

/** Battery band of a value, for the overview bars. */
export function batteryBand(value: number | null): 'critical' | 'low' | 'ok' | 'unknown' {
  if (value === null) {
    return 'unknown';
  }
  if (value < BATTERY_CRITICAL_PERCENT) {
    return 'critical';
  }
  return value < BATTERY_LOW_PERCENT ? 'low' : 'ok';
}
