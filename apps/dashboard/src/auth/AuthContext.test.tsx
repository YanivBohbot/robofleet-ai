import { QueryClientProvider } from '@tanstack/react-query';
import { act, renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { describe, expect, it } from 'vitest';

import { createQueryClient } from '../App';
import { LOGIN_OK, jsonResponse, problem, stubFetch } from '../test/fixtures';
import { AuthProvider, SESSION_EXPIRED_NOTICE, useAuth, useAuthedRequest } from './AuthContext';

function wrapper({ children }: { children: ReactNode }) {
  return (
    <QueryClientProvider client={createQueryClient()}>
      <AuthProvider>{children}</AuthProvider>
    </QueryClientProvider>
  );
}

function useAuthAndRequest() {
  return { auth: useAuth(), request: useAuthedRequest() };
}

describe('session expiry on 401', () => {
  it('ends the current session when its own request gets a 401', async () => {
    stubFetch((url) =>
      url === '/api/v1/auth/login'
        ? jsonResponse(200, { ...LOGIN_OK, access_token: 'token-a' })
        : problem(401, 'Unauthorized'),
    );
    const { result } = renderHook(useAuthAndRequest, { wrapper });
    await act(() => result.current.auth.login('a@robofleet.local', 'correct-horse-1'));

    await act(async () => {
      await expect(result.current.request('/api/v1/robots/live')).rejects.toThrow();
    });

    expect(result.current.auth.session).toBeNull();
    expect(result.current.auth.notice).toBe(SESSION_EXPIRED_NOTICE);
  });

  it('does not log out the next user when a request of an ended session gets a late 401', async () => {
    let logins = 0;
    stubFetch((url) => {
      if (url === '/api/v1/auth/login') {
        logins += 1;
        return jsonResponse(200, { ...LOGIN_OK, access_token: `token-${String(logins)}` });
      }
      return problem(401, 'Unauthorized');
    });
    const { result } = renderHook(useAuthAndRequest, { wrapper });
    await act(() => result.current.auth.login('a@robofleet.local', 'correct-horse-1'));
    // A request function bound to session A, as an in-flight poll would hold it.
    const requestOfA = result.current.request;

    act(() => {
      result.current.auth.logout();
    });
    await act(() => result.current.auth.login('b@robofleet.local', 'correct-horse-1'));
    expect(result.current.auth.session?.token).toBe('token-2');

    await act(async () => {
      await expect(requestOfA('/api/v1/robots/live')).rejects.toThrow();
    });

    expect(result.current.auth.session?.token).toBe('token-2');
    expect(result.current.auth.notice).toBeNull();
  });
});
