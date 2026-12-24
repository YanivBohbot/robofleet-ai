/**
 * The live progress line of the assistant: a `tool` event of the stream route becomes one plain
 * sentence about what the assistant is reading. The tool name is untrusted text from the network:
 * it only selects a label from this fixed list and is never shown itself, nor is the event id.
 * Tool names: services/fleet-agent (`tools/`, MCP tools prefixed `mongo_`).
 */
import { isRecord } from '../api/types';

export type ToolStatus = 'started' | 'succeeded' | 'failed';

export interface ToolEvent {
  id: string;
  name: string;
  status: ToolStatus;
}

const LABELS: ReadonlyMap<string, string> = new Map([
  ['get_fleet_live_state', 'Checking the fleet…'],
  ['get_robot_live_state', 'Checking the robot…'],
  ['list_registered_robots', 'Reading the robot registry…'],
  ['get_maintenance_history', 'Reading maintenance history…'],
  ['get_maintenance_watchlist', 'Checking the maintenance watchlist…'],
  ['get_telemetry_trend', 'Reading telemetry trends…'],
  ['propose_maintenance', 'Preparing a maintenance proposal…'],
]);

export const WORKING = 'Working…';

/** The line for a tool that started. Only `started` changes the line: ends need no news. */
export function toolLabel(name: string): string {
  return LABELS.get(name) ?? (name.startsWith('mongo_') ? 'Searching maintenance notes…' : WORKING);
}

/** A `tool` event's data, or null when it is malformed (then it is ignored, never shown). */
export function parseToolEvent(data: string): ToolEvent | null {
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    return null;
  }
  if (!isRecord(value)) {
    return null;
  }
  const { id, name, status } = value;
  if (
    typeof id !== 'string' ||
    typeof name !== 'string' ||
    (status !== 'started' && status !== 'succeeded' && status !== 'failed')
  ) {
    return null;
  }
  return { id, name, status };
}
