import type { IncomingMessage } from 'node:http';

import type { Role } from './roles';

/** The caller, as proven by a verified access token. Set on the request by the auth guard. */
export interface AuthenticatedUser {
  /** User id (the token's `sub`). */
  id: string;
  role: Role;
}

export interface AuthenticatedRequest extends IncomingMessage {
  user?: AuthenticatedUser;
}
