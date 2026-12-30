import { fireEvent, render, screen } from '@testing-library/react';

import { Root, createQueryClient } from '../App';
import { LOGIN_OK, jsonResponse, snapshotFixture, stubFetch } from './fixtures';

type Handler = Parameters<typeof stubFetch>[0];
/** Answers the requests it knows; undefined falls through to the default backend. */
type Override = (
  url: string,
  init: RequestInit | undefined,
) => Response | Promise<Response> | undefined;

/** Default backend: login succeeds, the live snapshot is the fixture, there are no missions. */
export function backend(override: Override | null = null): Handler {
  return (url, init) => {
    const response = override?.(url, init);
    if (response !== undefined) {
      return response;
    }
    if (url === '/api/v1/auth/login') {
      return jsonResponse(200, LOGIN_OK);
    }
    if (url === '/api/v1/robots/live') {
      return jsonResponse(200, snapshotFixture());
    }
    if (url.startsWith('/api/v1/missions?')) {
      return jsonResponse(200, { items: [] });
    }
    return jsonResponse(404, { title: 'Not Found', status: 404 });
  };
}

/** The default backend, logged in with `role`, plus `extra` answers. */
export function backendAs(role: string, extra: Override | null = null): Handler {
  return backend((url, init) => {
    if (url === '/api/v1/auth/login') {
      return jsonResponse(200, { ...LOGIN_OK, role });
    }
    return extra?.(url, init);
  });
}

export function renderApp(handler: Handler) {
  const fetchMock = stubFetch(handler);
  render(<Root queryClient={createQueryClient()} />);
  return fetchMock;
}

export function submitLogin(email = 'observer@robofleet.local', password = 'correct-horse-1') {
  fireEvent.change(screen.getByLabelText('Email'), { target: { value: email } });
  fireEvent.change(screen.getByLabelText('Password'), { target: { value: password } });
  fireEvent.click(screen.getByRole('button', { name: 'Log in' }));
}

/** Renders the app and logs in through the form; resolves once the dashboard is shown. */
export async function renderLoggedIn(handler: Handler) {
  const fetchMock = renderApp(handler);
  submitLogin();
  await screen.findByRole('button', { name: 'Log out' });
  return fetchMock;
}
