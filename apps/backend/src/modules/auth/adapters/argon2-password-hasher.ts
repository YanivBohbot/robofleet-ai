import { hash, verify, type Options } from '@node-rs/argon2';

import type { PasswordHasher } from '../application/ports';

/**
 * argon2id with the first OWASP Password Storage Cheat Sheet profile: 19 MiB of memory, 2 passes,
 * 1 lane (also the library defaults, stated here so a library upgrade cannot change them silently).
 * The algorithm is the library default, argon2id: `Algorithm` is an ambient const enum, which
 * `isolatedModules` cannot read as a value. The unit test pins all four through the PHC prefix
 * (`$argon2id$v=19$m=19456,t=2,p=1$`).
 * About 20-50 ms per hash on a laptop, and 19 MiB per concurrent login. The login rate limit bounds
 * this per client IP only (5 per minute), not globally. `verify` reads the parameters from the stored PHC string, so raising them later only
 * affects new hashes.
 */
export const ARGON2_OPTIONS: Readonly<Options> = {
  memoryCost: 19_456,
  timeCost: 2,
  parallelism: 1,
};

export class Argon2PasswordHasher implements PasswordHasher {
  hash(password: string): Promise<string> {
    return hash(password, ARGON2_OPTIONS);
  }

  verify(passwordHash: string, password: string): Promise<boolean> {
    return verify(passwordHash, password);
  }
}
