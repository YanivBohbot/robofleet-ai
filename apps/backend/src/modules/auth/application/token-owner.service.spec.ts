import { InvalidAccessTokenError, UnknownUserError } from '../domain/errors';
import type { User } from '../domain/user';
import type { AccessTokenService, UserRepository } from './ports';
import { TokenOwnerService } from './token-owner.service';

const SIMULATOR: User = {
  id: '66666666-6666-4666-8666-666666666666',
  email: 'simulator@robofleet.local',
  passwordHash: '$argon2id$v=19$m=19456,t=2,p=1$never-returned',
  role: 'ADMIN',
};

function setup(row: User | null) {
  const users: Pick<UserRepository, 'findById'> = {
    findById: (id) => Promise.resolve(row?.id === id ? row : null),
  };
  const tokens: Pick<AccessTokenService, 'verify'> = {
    verify: (token) =>
      token === 'good-token'
        ? Promise.resolve({ id: SIMULATOR.id, role: 'ADMIN' })
        : Promise.reject(new InvalidAccessTokenError()),
  };
  return new TokenOwnerService(tokens, users);
}

describe('TokenOwnerService', () => {
  it('tells whether the token belongs to the account, whatever the case of the email', async () => {
    const service = setup(SIMULATOR);

    expect(await service.ownsToken('Simulator@RoboFleet.local ', 'good-token')).toBe(true);
    // Another ADMIN is not the simulator: the account decides, not the role.
    expect(await service.ownsToken('admin@robofleet.local', 'good-token')).toBe(false);
  });

  it('rejects a token that is not valid', async () => {
    await expect(setup(SIMULATOR).ownsToken(SIMULATOR.email, 'bad')).rejects.toBeInstanceOf(
      InvalidAccessTokenError,
    );
  });

  it('rejects a valid token whose user was deleted', async () => {
    await expect(setup(null).ownsToken(SIMULATOR.email, 'good-token')).rejects.toBeInstanceOf(
      UnknownUserError,
    );
  });
});
