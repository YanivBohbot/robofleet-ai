import { InvalidCredentialsError } from '../domain/errors';
import type { User } from '../domain/user';
import { LoginService } from './login.service';
import type { AccessTokenService, PasswordHasher, UserRepository } from './ports';

const ALICE: User = {
  id: 'user-1',
  email: 'alice@robofleet.local',
  passwordHash: 'hash-of(right-password)',
  role: 'OBSERVER',
};

function setup() {
  const findByEmail = jest.fn((email: string) =>
    Promise.resolve(email === ALICE.email ? ALICE : null),
  );
  const users: UserRepository = { findByEmail, findById: jest.fn(), upsert: jest.fn() };
  const hasher = {
    hash: jest.fn((plain: string) => Promise.resolve(`hash-of(${plain})`)),
    verify: jest.fn((hash: string, plain: string) => Promise.resolve(hash === `hash-of(${plain})`)),
  } satisfies PasswordHasher;
  const issue = jest.fn((user: { id: string; role: User['role'] }) =>
    Promise.resolve({ accessToken: `token-for-${user.id}`, expiresInS: 900, role: user.role }),
  );
  const tokens: AccessTokenService = { issue, verify: jest.fn() };
  return { service: new LoginService(users, hasher, tokens), findByEmail, hasher, issue };
}

describe('LoginService', () => {
  it('returns a token for the right password', async () => {
    const { service } = setup();

    await expect(service.login('alice@robofleet.local', 'right-password')).resolves.toEqual({
      accessToken: 'token-for-user-1',
      expiresInS: 900,
      role: 'OBSERVER',
    });
  });

  it('normalizes the email (trim + lowercase) before the lookup', async () => {
    const { service, findByEmail } = setup();

    await service.login('  Alice@RoboFleet.LOCAL ', 'right-password');

    expect(findByEmail).toHaveBeenCalledWith('alice@robofleet.local');
  });

  it('rejects a wrong password with InvalidCredentialsError', async () => {
    const { service, issue } = setup();

    await expect(service.login('alice@robofleet.local', 'wrong-password')).rejects.toBeInstanceOf(
      InvalidCredentialsError,
    );
    expect(issue).not.toHaveBeenCalled();
  });

  it('rejects an unknown email with the same error, after a dummy verify (no timing oracle)', async () => {
    const { service, hasher } = setup();
    // The dummy hash is computed once, at construction (application boot).
    expect(hasher.hash).toHaveBeenCalledTimes(1);
    const dummyHash = await (hasher.hash.mock.results[0]?.value as Promise<string>);

    await expect(service.login('nobody@robofleet.local', 'any-password')).rejects.toBeInstanceOf(
      InvalidCredentialsError,
    );
    expect(hasher.verify).toHaveBeenCalledWith(dummyHash, 'any-password');
    expect(hasher.hash).toHaveBeenCalledTimes(1);
  });

  it('gives the unknown-email and the wrong-password errors the same message', async () => {
    const { service } = setup();
    const messageOf = (p: Promise<unknown>) =>
      p.then(
        () => '',
        (e: unknown) => (e instanceof Error ? e.message : ''),
      );

    const unknown = await messageOf(service.login('nobody@robofleet.local', 'x-password'));
    const wrong = await messageOf(service.login('alice@robofleet.local', 'x-password'));

    expect(unknown).toBe(wrong);
    expect(unknown).not.toBe('');
  });
});
