import { TimeoutError, withTimeout } from './with-timeout';

describe('withTimeout', () => {
  it('gives the result, or the error, of work that ends in time', async () => {
    expect(await withTimeout(Promise.resolve(42), 50)).toBe(42);
    await expect(withTimeout(Promise.reject(new Error('refused')), 50)).rejects.toThrow('refused');
  });

  it('rejects when the work never ends', async () => {
    await expect(withTimeout(new Promise(() => undefined), 10)).rejects.toBeInstanceOf(
      TimeoutError,
    );
  });
});
