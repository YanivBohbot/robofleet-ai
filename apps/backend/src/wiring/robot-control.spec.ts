import { TimeoutError } from '../common/async/with-timeout';
import { InvalidAccessTokenError, UnknownUserError } from '../modules/auth/domain/errors';
import { SimulatorAccountAccess } from './robot-control';

const access = (ownsToken: () => Promise<boolean>) =>
  new SimulatorAccountAccess({ ownsToken }, 'simulator@robofleet.local', 20);

describe('SimulatorAccountAccess (auth module -> control RobotChannelAccess port)', () => {
  it('allows the configured account and forbids any other', async () => {
    expect(await access(() => Promise.resolve(true)).check('token')).toBe('ALLOWED');
    expect(await access(() => Promise.resolve(false)).check('token')).toBe('FORBIDDEN');
  });

  it.each([new InvalidAccessTokenError(), new UnknownUserError()])(
    'answers UNAUTHENTICATED for %s',
    async (error) => {
      expect(await access(() => Promise.reject(error)).check('token')).toBe('UNAUTHENTICATED');
    },
  );

  it('gives up when the database hangs, so that the upgrade is refused', async () => {
    await expect(access(() => new Promise(() => undefined)).check('token')).rejects.toBeInstanceOf(
      TimeoutError,
    );
  });

  it('lets any other error through: it is never an access', async () => {
    await expect(
      access(() => Promise.reject(new Error('database is down'))).check('token'),
    ).rejects.toThrow('database is down');
  });
});
