import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { ModelBoundary } from './ModelBoundary';

function Broken(): never {
  throw new Error('Could not load /models/amr-rover.glb: 404');
}

describe('ModelBoundary', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders the model while it works', () => {
    render(
      <ModelBoundary fallback={<p>simple robot</p>}>
        <p>glTF robot</p>
      </ModelBoundary>,
    );
    expect(screen.getByText('glTF robot')).toBeTruthy();
    expect(screen.queryByText('simple robot')).toBeNull();
  });

  it('falls back to the simple robot when the model throws, and warns once per error', () => {
    // React logs caught render errors to console.error; keep the test output clean.
    vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined);
    render(
      <>
        <ModelBoundary fallback={<p>simple robot 1</p>}>
          <Broken />
        </ModelBoundary>
        <ModelBoundary fallback={<p>simple robot 2</p>}>
          <Broken />
        </ModelBoundary>
      </>,
    );
    expect(screen.getByText('simple robot 1')).toBeTruthy();
    expect(screen.getByText('simple robot 2')).toBeTruthy();
    expect(warn).toHaveBeenCalledTimes(1);
    expect(warn.mock.calls[0]?.[0]).toContain('drawing the simple robot instead');
  });
});
