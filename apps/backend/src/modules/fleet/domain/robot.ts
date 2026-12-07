/**
 * The robot registry's domain (plain TypeScript, no framework). Field names are camelCase here; the
 * HTTP adapter maps them to the contract's snake_case (docs/contracts/openapi.yaml `Robot`).
 */

/** `Capability` in openapi.yaml. */
export const CAPABILITIES = [
  'navigate',
  'transport',
  'inspect',
  'monitor',
  'charge_autonomously',
  'manipulate',
] as const;
export type Capability = (typeof CAPABILITIES)[number];

/** `Robot.lifecycle_state` in openapi.yaml. Registration always starts ACTIVE (Phase 1). */
export type LifecycleState = 'ACTIVE' | 'MAINTENANCE' | 'DECOMMISSIONED';

/** `RegisterRobotRequest.serial_number` in openapi.yaml: ASCII letters, digits and `-`, 1 to 40. */
export const SERIAL_NUMBER_PATTERN = /^[A-Za-z0-9-]{1,40}$/;

/** `RobotId` path parameter in openapi.yaml. */
export const ROBOT_ID_PATTERN = /^rbt-[a-z0-9-]{1,40}$/;

/**
 * `model` and `site_id` in openapi.yaml (request body and list filters). ASCII only: control
 * characters, NUL and lone surrogates must never reach PostgreSQL (which rejects NUL in text with an
 * error) or the logs. The simulator values (`sim-amr-v1`, `warehouse-1`) match.
 */
export const MODEL_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;
export const SITE_ID_PATTERN = /^[A-Za-z0-9._:-]{1,64}$/;

/** `firmware_version` and `software_version` in openapi.yaml (semver-like, no empty string). */
export const VERSION_PATTERN = /^[A-Za-z0-9.+_-]{1,32}$/;

/** What a caller asks to register. Omitted versions are `null`. */
export interface RobotRegistration {
  serialNumber: string;
  model: string;
  siteId: string;
  capabilities: readonly Capability[];
  firmwareVersion: string | null;
  softwareVersion: string | null;
}

export interface Robot extends RobotRegistration {
  robotId: string;
  lifecycleState: LifecycleState;
  registeredAt: Date;
}

/**
 * robot_id = `rbt-` + the lowercase serial (data-architecture.md, ROBOT). The simulator scenario and
 * its golden determinism hash already use `rbt-sim-amr-000N` for serial `SIM-AMR-000N`, so the
 * registry must derive the same id. The caller must have checked SERIAL_NUMBER_PATTERN: the result
 * then matches ROBOT_ID_PATTERN.
 */
export function deriveRobotId(serialNumber: string): string {
  return `rbt-${serialNumber.toLowerCase()}`;
}

/** Contract names of the attributes a registration is compared on, in contract order. */
export type RegistrationField =
  'serial_number' | 'model' | 'site_id' | 'capabilities' | 'firmware_version' | 'software_version';

function sameSet(a: readonly Capability[], b: readonly Capability[]): boolean {
  const left = new Set(a);
  const right = new Set(b);
  return left.size === right.size && [...left].every((c) => right.has(c));
}

/**
 * The attributes of `registration` that differ from the stored robot. Empty means a re-registration
 * is identical (idempotent 200); anything else is a conflict (409).
 * - serial_number is compared exactly (case-sensitive): `sim-amr-0001` after `SIM-AMR-0001` derives
 *   the same robot_id but is a different registration.
 * - capabilities are compared as a set.
 * - an omitted version (`null`) equals only a stored `null`.
 */
export function differingAttributes(
  stored: Robot,
  registration: RobotRegistration,
): RegistrationField[] {
  const differs: [RegistrationField, boolean][] = [
    ['serial_number', stored.serialNumber !== registration.serialNumber],
    ['model', stored.model !== registration.model],
    ['site_id', stored.siteId !== registration.siteId],
    ['capabilities', !sameSet(stored.capabilities, registration.capabilities)],
    ['firmware_version', stored.firmwareVersion !== registration.firmwareVersion],
    ['software_version', stored.softwareVersion !== registration.softwareVersion],
  ];
  return differs.filter(([, different]) => different).map(([field]) => field);
}
