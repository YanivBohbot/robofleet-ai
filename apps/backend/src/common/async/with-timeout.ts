export class TimeoutError extends Error {
  constructor(timeoutMs: number) {
    super(`No answer after ${String(timeoutMs)} ms`);
    this.name = 'TimeoutError';
  }
}

/**
 * The result of `work`, or a TimeoutError after `timeoutMs`. The work itself is not cancelled: a slow
 * database write may still succeed later.
 */
export async function withTimeout<T>(work: PromiseLike<T>, timeoutMs: number): Promise<T> {
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<never>((_resolve, reject) => {
    timer = setTimeout(() => {
      reject(new TimeoutError(timeoutMs));
    }, timeoutMs);
  });
  try {
    return await Promise.race([work, timeout]);
  } finally {
    clearTimeout(timer);
  }
}
