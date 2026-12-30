/**
 * The robot registry API (GET /api/v1/robots, GET /api/v1/robots/{id}, POST /api/v1/robots).
 *
 * The patterns and the capability list are copies of the backend's
 * (apps/backend/src/modules/fleet/domain/robot.ts, the source of docs/contracts/openapi.yaml
 * `RegisterRobotRequest`). The client checks them only to give early, readable feedback: the
 * backend validates every request again and is the real enforcement, RBAC included.
 */
import { ContractError, isRecord, oneOf, stringOrNull } from './types';

export const CAPABILITIES = [
  'navigate',
  'transport',
  'inspect',
  'monitor',
  'charge_autonomously',
  'manipulate',
] as const;
export type Capability = (typeof CAPABILITIES)[number];

export const LIFECYCLE_STATES = ['ACTIVE', 'MAINTENANCE', 'DECOMMISSIONED'] as const;
export type LifecycleState = (typeof LIFECYCLE_STATES)[number];

/** ASCII letters, digits and `-`, 1 to 40. robot_id = `rbt-` + its lowercase form. */
export const SERIAL_NUMBER_PATTERN = /^[A-Za-z0-9-]{1,40}$/;
export const ROBOT_ID_PATTERN = /^rbt-[a-z0-9-]{1,40}$/;
export const MODEL_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;
export const SITE_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;
export const VERSION_PATTERN = /^[A-Za-z0-9.+_-]{1,32}$/;

/** openapi `Robot`. */
export interface Robot {
  robot_id: string;
  serial_number: string;
  model: string;
  site_id: string;
  capabilities: Capability[];
  firmware_version: string | null;
  software_version: string | null;
  lifecycle_state: LifecycleState;
  /** Backend wall clock (RFC 3339), unlike the simulated `last_seen_at` of the live state. */
  registered_at: string;
}

export interface RobotPage {
  items: Robot[];
  next_cursor: string | null;
}

/** openapi `RegisterRobotRequest`. Versions are omitted when unknown (never "" or null). */
export interface RegisterRobotRequest {
  serial_number: string;
  model: string;
  site_id: string;
  capabilities: Capability[];
  firmware_version?: string;
  software_version?: string;
}

function requiredString(value: unknown, field: string): string {
  if (typeof value !== 'string') {
    throw new ContractError(field);
  }
  return value;
}

export function parseRobot(value: unknown): Robot {
  if (!isRecord(value)) {
    throw new ContractError('robot');
  }
  const { capabilities, lifecycle_state: lifecycle } = value;
  if (!Array.isArray(capabilities) || !capabilities.every((c) => oneOf(CAPABILITIES, c))) {
    throw new ContractError('capabilities');
  }
  if (!oneOf(LIFECYCLE_STATES, lifecycle)) {
    throw new ContractError('lifecycle_state');
  }
  return {
    robot_id: requiredString(value.robot_id, 'robot_id'),
    serial_number: requiredString(value.serial_number, 'serial_number'),
    model: requiredString(value.model, 'model'),
    site_id: requiredString(value.site_id, 'site_id'),
    capabilities,
    firmware_version: stringOrNull(value.firmware_version, 'firmware_version'),
    software_version: stringOrNull(value.software_version, 'software_version'),
    lifecycle_state: lifecycle,
    registered_at: requiredString(value.registered_at, 'registered_at'),
  };
}

export function parseRobotPage(value: unknown): RobotPage {
  if (!isRecord(value) || !Array.isArray(value.items)) {
    throw new ContractError('robot page');
  }
  return {
    items: value.items.map(parseRobot),
    next_cursor: stringOrNull(value.next_cursor, 'next_cursor'),
  };
}

/** robot_id derived by the backend from a serial number (data-architecture.md, ROBOT). */
export function deriveRobotId(serialNumber: string): string {
  return `rbt-${serialNumber.toLowerCase()}`;
}

/** True when the id can be put in a path. Ids come from API payloads, which are untrusted. */
export function isRobotId(value: string): boolean {
  return ROBOT_ID_PATTERN.test(value);
}

export type RobotPathSuffix =
  '' | '/live' | '/emergency-stop' | '/emergency-stop/reset' | '/manual-control';

/** `suffix` is a closed set: no caller can append untrusted text to the path. */
export function robotPath(robotId: string, suffix: RobotPathSuffix = ''): string {
  if (!isRobotId(robotId)) {
    throw new ContractError('robot_id');
  }
  return `/api/v1/robots/${encodeURIComponent(robotId)}${suffix}`;
}

// --- Registration form ---------------------------------------------------------------------------

export type RegisterField =
  'serial_number' | 'model' | 'site_id' | 'capabilities' | 'firmware_version' | 'software_version';

/** Form order: the first invalid field in this order gets the focus. */
export const REGISTER_FIELDS: readonly RegisterField[] = [
  'serial_number',
  'model',
  'site_id',
  'capabilities',
  'firmware_version',
  'software_version',
];

export interface RegisterFormValues {
  serial_number: string;
  model: string;
  site_id: string;
  capabilities: readonly Capability[];
  /** "" means "not given": the field is then omitted from the request. */
  firmware_version: string;
  software_version: string;
}

export type FieldErrors = Partial<Record<RegisterField, string>>;

const MODEL_SITE_RULE = '1 to 64 characters: letters, digits, and . _ : - (no spaces).';
const VERSION_RULE = '1 to 32 characters: letters, digits, and . + _ - (no spaces).';

/**
 * Client-side checks that mirror RegisterRobotDto. Returns the request body when every field is
 * valid, or one message per invalid field.
 */
export function validateRegistration(
  values: RegisterFormValues,
): { ok: true; body: RegisterRobotRequest } | { ok: false; errors: FieldErrors } {
  const errors: FieldErrors = {};
  if (values.serial_number === '') {
    errors.serial_number = 'Enter a serial number.';
  } else if (!SERIAL_NUMBER_PATTERN.test(values.serial_number)) {
    errors.serial_number = '1 to 40 characters: letters, digits and - (no spaces).';
  }
  if (values.model === '') {
    errors.model = 'Enter a model.';
  } else if (!MODEL_PATTERN.test(values.model)) {
    errors.model = MODEL_SITE_RULE;
  }
  if (values.site_id === '') {
    errors.site_id = 'Enter a site id.';
  } else if (!SITE_ID_PATTERN.test(values.site_id)) {
    errors.site_id = MODEL_SITE_RULE;
  }
  const unique = new Set(values.capabilities);
  if (
    unique.size !== values.capabilities.length ||
    !values.capabilities.every((c) => oneOf(CAPABILITIES, c))
  ) {
    errors.capabilities = 'Pick each capability at most once, from the list.';
  }
  if (values.firmware_version !== '' && !VERSION_PATTERN.test(values.firmware_version)) {
    errors.firmware_version = VERSION_RULE;
  }
  if (values.software_version !== '' && !VERSION_PATTERN.test(values.software_version)) {
    errors.software_version = VERSION_RULE;
  }
  if (Object.keys(errors).length > 0) {
    return { ok: false, errors };
  }
  const body: RegisterRobotRequest = {
    serial_number: values.serial_number,
    model: values.model,
    site_id: values.site_id,
    // Contract order, so the request does not depend on the click order.
    capabilities: CAPABILITIES.filter((c) => unique.has(c)),
  };
  if (values.firmware_version !== '') {
    body.firmware_version = values.firmware_version;
  }
  if (values.software_version !== '') {
    body.software_version = values.software_version;
  }
  return { ok: true, body };
}

/** The form field a problem-details `field` path points to (`capabilities.0` -> capabilities). */
export function registerFieldOf(path: string | undefined): RegisterField | null {
  const head = path?.split('.', 1)[0];
  return REGISTER_FIELDS.find((field) => field === head) ?? null;
}
