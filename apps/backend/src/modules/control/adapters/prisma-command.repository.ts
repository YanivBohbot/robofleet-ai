import { withTimeout } from '../../../common/async/with-timeout';
import type { PrismaClient } from '../../../infrastructure/prisma/prisma.module';
import type {
  AnswerRecord,
  CommandRecord,
  CommandRepository,
  NoAnswerResult,
} from '../application/ports';

/** The control module may only use its own `control.commands` table (also checked by ESLint). */
export type ControlPrisma = Pick<PrismaClient, 'robotCommand'>;

/** A database that hangs must not hold a command: Prisma's pool has no timeout of its own here. */
export const COMMAND_WRITE_TIMEOUT_MS = 2_000;

/** Commands in `control.commands`. The control module is the only writer of this schema. */
export class PrismaCommandRepository implements CommandRepository {
  constructor(private readonly prisma: ControlPrisma) {}

  async create(record: CommandRecord): Promise<void> {
    await this.write(this.prisma.robotCommand.create({ data: { ...record, result: 'PENDING' } }));
  }

  async saveAnswer(answer: AnswerRecord): Promise<void> {
    const { commandId, robotId, result, reason, answeredAt } = answer;
    await this.write(
      this.prisma.robotCommand.updateMany({
        where: { commandId, robotId, result: { in: ['PENDING', 'NOT_CONFIRMED'] } },
        data: { result, reason, answeredAt },
      }),
    );
  }

  async saveNoAnswer(commandId: string, result: NoAnswerResult): Promise<void> {
    await this.write(
      this.prisma.robotCommand.updateMany({
        where: { commandId, result: 'PENDING' },
        data: { result },
      }),
    );
  }

  private write(query: PromiseLike<unknown>): Promise<unknown> {
    return withTimeout(query, COMMAND_WRITE_TIMEOUT_MS);
  }
}
