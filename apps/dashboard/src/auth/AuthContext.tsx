import { useQueryClient } from '@tanstack/react-query';
import {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react';

import {
  isUnauthorized,
  requestJson,
  requestJsonWithStatus,
  type JsonResponse,
  type RequestOptions,
} from '../api/http';
import { parseLoginResponse } from '../api/types';

/**
 * The session lives in React state only: no localStorage or sessionStorage, so a page reload logs
 * the user out (backlog P3-02: token kept in memory, so a script injected later cannot read it
 * back from storage). There is no refresh token: when the 15-minute token expires, the next call
 * gets a 401 and the user logs in again.
 */
export interface Session {
  token: string;
  role: string;
  email: string;
}

type AuthedRequest = (path: string, options?: Omit<RequestOptions, 'token'>) => Promise<unknown>;
type AuthedRequestWithStatus = (
  path: string,
  options?: Omit<RequestOptions, 'token'>,
) => Promise<JsonResponse>;

interface AuthContextValue {
  session: Session | null;
  /** Why the last session ended, shown on the login screen. */
  notice: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: (notice?: string) => void;
  /**
   * Ends the session after a 401, but only if `token` is still the current session's token: a slow
   * request from a session that already ended must not log out the next user.
   */
  expireSession: (token: string | null) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const SESSION_EXPIRED_NOTICE = 'Your session ended. Log in again to continue.';

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [session, setSession] = useState<Session | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  /** The current token, read by expireSession without re-creating every request function. */
  const currentToken = useRef<string | null>(null);

  const logout = useCallback(
    (reason?: string) => {
      currentToken.current = null;
      setSession(null);
      setNotice(reason ?? null);
      // Drop every cached response, so nothing from this session shows after the next login.
      queryClient.clear();
    },
    [queryClient],
  );

  const expireSession = useCallback(
    (token: string | null) => {
      if (token !== null && token === currentToken.current) {
        logout(SESSION_EXPIRED_NOTICE);
      }
    },
    [logout],
  );

  const login = useCallback(async (email: string, password: string) => {
    const body = await requestJson('/api/v1/auth/login', {
      method: 'POST',
      body: { email, password },
    });
    const response = parseLoginResponse(body);
    setNotice(null);
    currentToken.current = response.access_token;
    setSession({ token: response.access_token, role: response.role, email });
  }, []);

  const value = useMemo(
    () => ({ session, notice, login, logout, expireSession }),
    [session, notice, login, logout, expireSession],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (value === null) {
    throw new Error('useAuth must be used inside <AuthProvider>');
  }
  return value;
}

/** Runs a call with the current token; a 401 from it ends that session, then is rethrown. */
export type SessionGuard = <T>(run: (token: string | null) => Promise<T>) => Promise<T>;

/**
 * The one place where a 401 ends the session (back to the login screen) before the error reaches
 * the caller. Every authenticated call goes through it: JSON requests and the assistant's stream.
 */
export function useSessionGuard(): SessionGuard {
  const { session, expireSession } = useAuth();
  const token = session?.token ?? null;
  return useCallback(
    async <T,>(run: (token: string | null) => Promise<T>): Promise<T> => {
      try {
        return await run(token);
      } catch (error) {
        if (isUnauthorized(error)) {
          expireSession(token);
        }
        throw error;
      }
    },
    [token, expireSession],
  );
}

/** A JSON request function bound to the current token, behind the session guard. */
export function useAuthedRequest(): AuthedRequest {
  const guard = useSessionGuard();
  return useCallback(
    (path, options = {}) => guard((token) => requestJson(path, { ...options, token })),
    [guard],
  );
}

/** Same as useAuthedRequest, but also resolves with the 2xx status (201 vs 200). */
export function useAuthedRequestWithStatus(): AuthedRequestWithStatus {
  const guard = useSessionGuard();
  return useCallback(
    (path, options = {}) => guard((token) => requestJsonWithStatus(path, { ...options, token })),
    [guard],
  );
}
