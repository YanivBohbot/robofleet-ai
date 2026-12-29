import type {
  AnswerRecord,
  CloseReason,
  CommandRecord,
  CommandRepository,
  NoAnswerResult,
  RegisteredRobots,
  RobotConnection,
} from '../../src/modules/control/application/ports';

export interface StoredCommand extends CommandRecord {
  result: 'PENDING' | AnswerRecord['result'] | NoAnswerResult;
  reason: string | null;
  answeredAt: Date | null;
}

/** In-memory CommandRepository with the update rules of the Prisma adapter. */
export class InMemoryCommandRepository implements CommandRepository {
  readonly rows = new Map<string, StoredCommand>();
  /** 'down': every call is refused. 'hanging': no call ever answers. */
  database: 'up' | 'down' | 'hanging' = 'up';

  async create(record: CommandRecord): Promise<void> {
    await reach(this.database);
    this.rows.set(record.commandId, {
      ...record,
      result: 'PENDING',
      reason: null,
      answeredAt: null,
    });
  }

  async saveAnswer(answer: AnswerRecord): Promise<void> {
    await reach(this.database);
    const row = this.rows.get(answer.commandId);
    if (row?.robotId === answer.robotId && ['PENDING', 'NOT_CONFIRMED'].includes(row.result)) {
      Object.assign(row, answer);
    }
  }

  async saveNoAnswer(commandId: string, result: NoAnswerResult): Promise<void> {
    await reach(this.database);
    const row = this.rows.get(commandId);
    if (row?.result === 'PENDING') {
      row.result = result;
    }
  }
}

function reach(database: 'up' | 'down' | 'hanging'): Promise<void> {
  if (database === 'hanging') {
    return new Promise(() => undefined);
  }
  return database === 'down' ? Promise.reject(new Error('database is down')) : Promise.resolve();
}

export class FakeRegisteredRobots implements RegisteredRobots {
  readonly robotIds = new Set<string>();
  /** 'down': every call is refused. 'hanging': no call ever answers. */
  database: 'up' | 'down' | 'hanging' = 'up';

  async isRegistered(robotId: string): Promise<boolean> {
    await reach(this.database);
    return this.robotIds.has(robotId);
  }

  async registeredAmong(robotIds: readonly string[]): Promise<Set<string>> {
    await reach(this.database);
    return new Set(robotIds.filter((id) => this.robotIds.has(id)));
  }
}

export interface SentCommand {
  command_id: string;
  robot_id: string;
  type: string;
  expires_at: string;
  mission_id: string | null;
  target: { x_m: number; y_m: number } | null;
  /** START_MANUAL and END_MANUAL only. */
  session_id?: string;
}

export interface SentDrive {
  robot_id: string;
  session_id: string;
  sequence: number;
  expires_at: string;
  linear_mps: number;
  angular_radps: number;
}

export type SentMessage =
  { event: 'command'; data: SentCommand } | { event: 'drive'; data: SentDrive };

/** A connection that keeps what the backend sent and how it was closed. */
export class FakeRobotConnection implements RobotConnection {
  readonly commands: SentCommand[] = [];
  readonly drives: SentDrive[] = [];
  closedWith: CloseReason | undefined;
  /** Called with every command, to answer it at once. */
  onCommand: ((command: SentCommand) => void) | undefined;

  send(message: string): void {
    const { event, data } = JSON.parse(message) as SentMessage;
    if (event === 'drive') {
      this.drives.push(data);
      return;
    }
    this.commands.push(data);
    this.onCommand?.(data);
  }

  close(reason: CloseReason): void {
    this.closedWith = reason;
  }
}

/** Lets every settled promise run its callbacks. */
export function settle(): Promise<void> {
  return new Promise((resolve) => setImmediate(resolve));
}
