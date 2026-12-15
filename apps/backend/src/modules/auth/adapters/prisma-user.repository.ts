import type { Role } from '../../../common/auth/roles';
import type { PrismaClient } from '../../../infrastructure/prisma/prisma.module';
import type { UserRepository } from '../application/ports';
import type { User } from '../domain/user';

const USER_COLUMNS = { id: true, email: true, passwordHash: true, role: true } as const;

/**
 * `users.id` is a PostgreSQL `uuid`: any other string would make the query fail (SQLSTATE 22P02),
 * which surfaces as a 500. Such an id cannot name a user, so it is answered `null` without a query.
 */
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/**
 * Users in `identity.users`. The auth module is the only writer of the `identity` schema; other
 * modules never query these tables. The Prisma `Role` enum and the domain `Role` are the same string
 * union, and both directions of this mapping are type-checked.
 */
export class PrismaUserRepository implements UserRepository {
  constructor(private readonly prisma: PrismaClient) {}

  findByEmail(email: string): Promise<User | null> {
    return this.prisma.user.findUnique({ where: { email }, select: USER_COLUMNS });
  }

  findById(id: string): Promise<User | null> {
    if (!UUID.test(id)) {
      return Promise.resolve(null);
    }
    return this.prisma.user.findUnique({ where: { id }, select: USER_COLUMNS });
  }

  upsert(input: { email: string; passwordHash: string; role: Role }): Promise<User> {
    return this.prisma.user.upsert({
      where: { email: input.email },
      create: input,
      update: { passwordHash: input.passwordHash, role: input.role },
      select: USER_COLUMNS,
    });
  }
}
