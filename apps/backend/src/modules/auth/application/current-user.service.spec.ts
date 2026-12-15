import { UnknownUserError } from '../domain/errors';
import type { User } from '../domain/user';
import { CurrentUserService } from './current-user.service';
import type { UserRepository } from './ports';

const STORED: User = {
  id: '33333333-3333-4333-8333-333333333333',
  email: 'maint@robofleet.local',
  passwordHash: '$argon2id$v=19$m=19456,t=2,p=1$never-returned',
  role: 'MAINTENANCE_ENGINEER',
};

function setup(row: User | null) {
  const findById = jest.fn(() => Promise.resolve(row));
  const users: Pick<UserRepository, 'findById'> = { findById };
  return { service: new CurrentUserService(users), findById };
}

describe('CurrentUserService', () => {
  it('returns the id and the STORED role of the user the token names', async () => {
    const { service, findById } = setup(STORED);

    const current = await service.current(STORED.id);

    expect(findById).toHaveBeenCalledWith(STORED.id);
    // Exactly id + role: no email, no password hash.
    expect(current).toEqual({ id: STORED.id, role: 'MAINTENANCE_ENGINEER' });
  });

  it('rejects with UnknownUserError when the user no longer exists', async () => {
    const { service } = setup(null);

    await expect(service.current(STORED.id)).rejects.toBeInstanceOf(UnknownUserError);
  });

  it('gives UnknownUserError the same message as an invalid token (no account oracle)', () => {
    expect(new UnknownUserError().message).toBe('Missing or invalid access token.');
  });
});
