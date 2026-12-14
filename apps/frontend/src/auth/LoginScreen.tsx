import { useId, useState, type SubmitEvent } from 'react';

import { ApiError, NetworkError } from '../api/http';
import { AmrIllustration } from '../ui/AmrIllustration';
import { useAuth } from './AuthContext';

const BACKEND_UNREACHABLE =
  'The server cannot be reached. Check that the backend is running on 127.0.0.1:3000.';

/** A readable message for a failed login. Never echoes server text for 5xx. */
export function loginErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    switch (error.status) {
      case 401:
        return 'Email or password is incorrect.';
      case 429:
        return 'Too many login attempts. Wait a minute, then try again.';
      case 400:
        return 'Enter a valid email address and a password of at least 8 characters.';
      // The Vite dev proxy answers 502 (or 504) when the backend is not listening.
      case 502:
      case 504:
        return BACKEND_UNREACHABLE;
      default:
        return error.status >= 500
          ? 'The server could not log you in right now. Try again in a moment.'
          : `Login failed (HTTP ${String(error.status)}).`;
    }
  }
  if (error instanceof NetworkError) {
    return BACKEND_UNREACHABLE;
  }
  return 'Login failed because the server sent an unexpected answer.';
}

export function LoginScreen() {
  const { login, notice } = useAuth();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const errorId = useId();

  async function submit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    setPending(true);
    setError(null);
    try {
      await login(email.trim(), password);
    } catch (caught) {
      setError(loginErrorMessage(caught));
      setPending(false);
    }
  }

  return (
    <main className="login">
      <div className="login__panel">
        <div className="login__art">
          <AmrIllustration />
        </div>
        <h1 className="login__title">RoboFleet AI</h1>
        <p className="login__subtitle">Fleet console for the simulated warehouse.</p>
        {notice !== null && (
          <p className="notice" role="status">
            {notice}
          </p>
        )}
        <form
          className="login__form"
          onSubmit={(event) => {
            void submit(event);
          }}
          aria-describedby={error === null ? undefined : errorId}
          noValidate
        >
          <label className="field">
            <span className="field__label">Email</span>
            <input
              className="field__input"
              type="email"
              name="email"
              autoComplete="username"
              required
              value={email}
              onChange={(event) => {
                setEmail(event.target.value);
              }}
            />
          </label>
          <label className="field">
            <span className="field__label">Password</span>
            <input
              className="field__input"
              type="password"
              name="password"
              autoComplete="current-password"
              required
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
              }}
            />
          </label>
          {error !== null && (
            <p id={errorId} className="form-error" role="alert">
              {error}
            </p>
          )}
          <button className="button button--primary" type="submit" disabled={pending}>
            {pending ? 'Logging in…' : 'Log in'}
          </button>
        </form>
        <p className="login__footnote">
          Simulation only. This console is not a certified safety system.
        </p>
      </div>
    </main>
  );
}
