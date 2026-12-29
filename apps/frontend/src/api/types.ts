/**
 * Wire types of the REST API (docs/contracts/openapi.yaml) and the assistant chat API, plus small
 * runtime parsers. Response bodies are untrusted: they are checked before the UI uses them, so a
 * malformed payload becomes a typed error instead of a render crash.
 */

export const CONNECTIVITY_STATES = ['UNKNOWN', 'ONLINE', 'STALE', 'OFFLINE'] as const;
export type Connectivity = (typeof CONNECTIVITY_STATES)[number];

export const OPERATIONAL_STATUSES = [
  'IDLE',
  'MOVING',
  'EXECUTING_MISSION',
  'CHARGING',
  'ERROR',
  'EMERGENCY_STOPPED',
  'MAINTENANCE',
] as const;
export type OperationalStatus = (typeof OPERATIONAL_STATUSES)[number];

/** A pose in the `map` frame (REP-103: x east, y north, metres; yaw in radians, CCW from +x). */
export interface Pose {
  frame_id: 'map';
  x_m: number;
  y_m: number;
  yaw_rad: number;
}

/** openapi `RobotLiveState`. null means unknown. */
export interface RobotLiveState {
  robot_id: string;
  connectivity: Connectivity;
  operational_status: OperationalStatus | null;
  pose: Pose | null;
  battery_percentage: number | null;
  charging: boolean | null;
  temperature_c: number | null;
  mission_id: string | null;
  mission_progress_percent: number | null;
  /** Simulated clock (RFC 3339), NOT wall-clock time. Never compare it with Date.now(). */
  last_seen_at: string | null;
}

/** 200 body of GET /api/v1/robots/live. */
export interface LiveSnapshot {
  items: RobotLiveState[];
  generated_at: string;
}

/** 200 body of POST /api/v1/auth/login. */
export interface LoginResponse {
  access_token: string;
  token_type: 'Bearer';
  expires_in_s: number;
  role: string;
}

/** RFC 9457 problem details (openapi `Problem`), as far as the UI reads them. */
export interface Problem {
  title?: string;
  status?: number;
  detail?: string;
  /** Field-level problems (400 validation, 409 differing attributes). `field` is a dotted path. */
  errors?: ProblemFieldError[];
  /**
   * RFC 9457 extension of the fleet agent's 409 (ADR-0020): the maintenance proposal that is
   * still waiting for this user's decision.
   */
  needs_approval?: NeedsApproval;
}

export interface ProblemFieldError {
  field?: string;
  message: string;
}

export interface ChatHistoryItem {
  role: 'user' | 'assistant';
  content: string;
}

export const PROPOSAL_PRIORITIES = ['low', 'medium', 'high'] as const;
export type ProposalPriority = (typeof PROPOSAL_PRIORITIES)[number];

/**
 * A maintenance work order the fleet agent proposes and a human must decide on (ADR-0020,
 * `NeedsApproval` in services/fleet-agent .../api/contract/schemas.py). `summary` is model text:
 * untrusted, always rendered as plain text. `interrupt_id` is opaque and only sent back.
 */
export interface NeedsApproval {
  interrupt_id: string;
  robot_id: string;
  summary: string;
  priority: ProposalPriority;
}

/**
 * What a decision did, built by the server from the facts, never by the model (approve responses
 * of POST /assistant/v1/chat/approve). The UI states the outcome from this, not from `answer`.
 */
export interface DecisionOutcome {
  decision: 'approve' | 'reject';
  robot_id: string;
  work_order_created: boolean;
}

/** 200 body of POST /assistant/v1/chat and of POST /assistant/v1/chat/approve. */
export interface ChatAnswer {
  answer: string;
  refused: boolean;
  tools_used: string[];
  correlation_id: string;
  /** Present only when the run stopped on a maintenance proposal (ADR-0020). */
  needs_approval?: NeedsApproval;
  /** Present on decision answers only. */
  decision_outcome?: DecisionOutcome;
}

/** The payload did not match the contract. */
export class ContractError extends Error {
  constructor(what: string) {
    super(`Unexpected response shape: ${what}`);
    this.name = 'ContractError';
  }
}

/** Ids come from API payloads, which are untrusted: only a UUID goes into a path. */
export function isUuid(value: unknown): value is string {
  return typeof value === 'string' && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value);
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function finiteOrNull(value: unknown, field: string): number | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ContractError(field);
  }
  return value;
}

export function stringOrNull(value: unknown, field: string): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value !== 'string') {
    throw new ContractError(field);
  }
  return value;
}

export function oneOf<T extends string>(allowed: readonly T[], value: unknown): value is T {
  return typeof value === 'string' && (allowed as readonly string[]).includes(value);
}

export function parsePose(value: unknown): Pose | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (!isRecord(value)) {
    throw new ContractError('pose');
  }
  const x = finiteOrNull(value.x_m, 'pose.x_m');
  const y = finiteOrNull(value.y_m, 'pose.y_m');
  const yaw = finiteOrNull(value.yaw_rad, 'pose.yaw_rad');
  // The backend sends a pose all or nothing; a partial pose is unknown, not a guess.
  if (x === null || y === null || yaw === null) {
    return null;
  }
  return { frame_id: 'map', x_m: x, y_m: y, yaw_rad: yaw };
}

export function parseRobotLiveState(value: unknown): RobotLiveState {
  if (!isRecord(value) || typeof value.robot_id !== 'string') {
    throw new ContractError('robot live state');
  }
  const { connectivity, operational_status: status, charging } = value;
  if (!oneOf(CONNECTIVITY_STATES, connectivity)) {
    throw new ContractError('connectivity');
  }
  if (status !== null && status !== undefined && !oneOf(OPERATIONAL_STATUSES, status)) {
    throw new ContractError('operational_status');
  }
  if (charging !== null && charging !== undefined && typeof charging !== 'boolean') {
    throw new ContractError('charging');
  }
  return {
    robot_id: value.robot_id,
    connectivity,
    operational_status: status ?? null,
    pose: parsePose(value.pose),
    battery_percentage: finiteOrNull(value.battery_percentage, 'battery_percentage'),
    charging: charging ?? null,
    temperature_c: finiteOrNull(value.temperature_c, 'temperature_c'),
    mission_id: stringOrNull(value.mission_id, 'mission_id'),
    mission_progress_percent: finiteOrNull(
      value.mission_progress_percent,
      'mission_progress_percent',
    ),
    last_seen_at: stringOrNull(value.last_seen_at, 'last_seen_at'),
  };
}

export function parseLiveSnapshot(value: unknown): LiveSnapshot {
  if (!isRecord(value) || !Array.isArray(value.items) || typeof value.generated_at !== 'string') {
    throw new ContractError('live snapshot');
  }
  return { items: value.items.map(parseRobotLiveState), generated_at: value.generated_at };
}

export function parseLoginResponse(value: unknown): LoginResponse {
  if (
    !isRecord(value) ||
    typeof value.access_token !== 'string' ||
    value.access_token === '' ||
    typeof value.expires_in_s !== 'number' ||
    typeof value.role !== 'string'
  ) {
    throw new ContractError('login response');
  }
  return {
    access_token: value.access_token,
    token_type: 'Bearer',
    expires_in_s: value.expires_in_s,
    role: value.role,
  };
}

export function parseChatAnswer(value: unknown): ChatAnswer {
  if (
    !isRecord(value) ||
    typeof value.answer !== 'string' ||
    typeof value.refused !== 'boolean' ||
    !Array.isArray(value.tools_used) ||
    !value.tools_used.every((tool) => typeof tool === 'string')
  ) {
    throw new ContractError('chat answer');
  }
  const answer: ChatAnswer = {
    answer: value.answer,
    refused: value.refused,
    tools_used: value.tools_used,
    correlation_id: typeof value.correlation_id === 'string' ? value.correlation_id : '',
  };
  if (value.needs_approval !== undefined && value.needs_approval !== null) {
    const proposal = parseNeedsApproval(value.needs_approval);
    if (proposal === null) {
      throw new ContractError('needs_approval');
    }
    answer.needs_approval = proposal;
  }
  if (value.decision_outcome !== undefined && value.decision_outcome !== null) {
    answer.decision_outcome = parseDecisionOutcome(value.decision_outcome);
  }
  return answer;
}

function parseDecisionOutcome(value: unknown): DecisionOutcome {
  if (
    !isRecord(value) ||
    !oneOf(['approve', 'reject'] as const, value.decision) ||
    typeof value.robot_id !== 'string' ||
    typeof value.work_order_created !== 'boolean'
  ) {
    throw new ContractError('decision_outcome');
  }
  return {
    decision: value.decision,
    robot_id: value.robot_id,
    work_order_created: value.work_order_created,
  };
}

/** A well-formed `needs_approval`, or null. Every field is checked: the card shows them all. */
export function parseNeedsApproval(value: unknown): NeedsApproval | null {
  if (
    !isRecord(value) ||
    typeof value.interrupt_id !== 'string' ||
    value.interrupt_id === '' ||
    typeof value.robot_id !== 'string' ||
    typeof value.summary !== 'string' ||
    !oneOf(PROPOSAL_PRIORITIES, value.priority)
  ) {
    return null;
  }
  return {
    interrupt_id: value.interrupt_id,
    robot_id: value.robot_id,
    summary: value.summary,
    priority: value.priority,
  };
}

export function parseProblem(value: unknown): Problem | null {
  if (!isRecord(value)) {
    return null;
  }
  const problem: Problem = {};
  if (typeof value.title === 'string') {
    problem.title = value.title;
  }
  if (typeof value.status === 'number') {
    problem.status = value.status;
  }
  if (typeof value.detail === 'string') {
    problem.detail = value.detail;
  }
  if (Array.isArray(value.errors)) {
    // Keep the well-formed entries only: a problem body is untrusted, and errors are advisory.
    const errors: ProblemFieldError[] = [];
    for (const entry of value.errors) {
      if (isRecord(entry) && typeof entry.message === 'string') {
        errors.push(
          typeof entry.field === 'string'
            ? { field: entry.field, message: entry.message }
            : { message: entry.message },
        );
      }
    }
    problem.errors = errors;
  }
  // Advisory like `errors`: a malformed proposal is dropped, never thrown (shared parser).
  const proposal = parseNeedsApproval(value.needs_approval);
  if (proposal !== null) {
    problem.needs_approval = proposal;
  }
  return problem;
}
