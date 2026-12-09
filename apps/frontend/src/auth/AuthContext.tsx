import { useQueryClient } from '@tanstack/react-query';
import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';

import { isUnauthorized, requestJson, type RequestOptions } from '../api/http';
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

interface AuthContextValue {
  session: Session | null;
  /** Why the last session ended, shown on the login screen. */
  notice: string | null;
  login: (email: string, password: string) => Promise<void>;
  logout: (notice?: string) => void;
}

const AuthContext = createContext<AuthContextValue | null>(null);

export const SESSION_EXPIRED_NOTICE = 'Your session ended. Log in again to continue.';

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const [session, setSession] = useState<Session | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const logout = useCallback(
    (reason?: string) => {
      setSession(null);
      setNotice(reason ?? null);
      // Drop every cached response, so nothing from this session shows after the next login.
      queryClient.clear();
    },
    [queryClient],
  );

  const login = useCallback(async (email: string, password: string) => {
    const body = await requestJson('/api/v1/auth/login', {
      method: 'POST',
      body: { email, password },
    });
    const response = parseLoginResponse(body);
    setNotice(null);
    setSession({ token: response.access_token, role: response.role, email });
  }, []);

  const value = useMemo(
    () => ({ session, notice, login, logout }),
    [session, notice, login, logout],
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

/**
 * A request function bound to the current token. Any 401 from an authenticated call ends the
 * session (back to the login screen) before the error reaches the caller.
 */
export function useAuthedRequest(): AuthedRequest {
  const { session, logout } = useAuth();
  const token = session?.token ?? null;
  return useCallback(
    async (path, options = {}) => {
      try {
        return await requestJson(path, { ...options, token });
      } catch (error) {
        if (isUnauthorized(error)) {
          logout(SESSION_EXPIRED_NOTICE);
        }
        throw error;
      }
    },
    [token, logout],
  );
}
