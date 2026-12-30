import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import { jsonBody, problem } from '../test/fixtures';
import { backend, renderApp, submitLogin } from '../test/renderApp';

describe('login form', () => {
  it('shows a readable message on 401 and stays on the login screen', async () => {
    renderApp(backend(() => problem(401, 'Unauthorized', 'Invalid email or password.')));
    submitLogin();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Email or password is incorrect.');
    expect(screen.queryByRole('button', { name: 'Log out' })).toBeNull();
  });

  it('shows a readable message on 429', async () => {
    renderApp(backend(() => problem(429, 'Too Many Requests')));
    submitLogin();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toBe('Too many login attempts. Wait a minute, then try again.');
  });

  it('explains when the backend cannot be reached', async () => {
    renderApp(() => {
      throw new TypeError('Failed to fetch');
    });
    submitLogin();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('cannot be reached');
  });

  it('treats a 502 from the dev proxy as an unreachable backend', async () => {
    renderApp(() => new Response('', { status: 502, headers: { 'Content-Type': 'text/plain' } }));
    submitLogin();
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('cannot be reached');
  });

  it('logs in, shows the role, and keeps the token out of web storage', async () => {
    const fetchMock = renderApp(backend());
    submitLogin('observer@robofleet.local', 'correct-horse-1');
    await screen.findByRole('button', { name: 'Log out' });
    screen.getByText('Observer');

    const [url, init] = fetchMock.mock.calls[0] ?? [];
    expect(url).toBe('/api/v1/auth/login');
    expect(jsonBody(init)).toEqual({
      email: 'observer@robofleet.local',
      password: 'correct-horse-1',
    });
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('sends the token on the live-state poll', async () => {
    const fetchMock = renderApp(backend());
    submitLogin();
    await screen.findByRole('table', { name: 'Fleet' });
    const liveCall = fetchMock.mock.calls.find(([url]) => url === '/api/v1/robots/live');
    const headers = liveCall?.[1]?.headers as Record<string, string> | undefined;
    expect(headers?.Authorization).toBe('Bearer test-token');
  });
});
