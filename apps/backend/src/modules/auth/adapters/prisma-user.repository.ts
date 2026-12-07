import type { Role } from '../../../common/auth/roles';
import type { PrismaClient } from '../../../infrastructure/prisma/prisma.module';
import type { UserRepository } from '../application/ports';
import type { User } from '../domain/user';

const USER_COLUMNS = { id: true, email: true, passwordHash: true, role: true } as const;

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

  upsert(input: { email: string; passwordHash: string; role: Role }): Promise<User> {
    return this.prisma.user.upsert({
      where: { email: input.email },
      create: input,
      update: { passwordHash: input.passwordHash, role: input.role },
      select: USER_COLUMNS,
    });
  }
}
