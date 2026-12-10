import { describe, expect, it } from 'vitest';

import { homeView, isReadOnlyRole, visibleViews } from './views';

const ids = (role: string) => visibleViews(role).map((view) => view.id);

describe('role views', () => {
  it.each([
    ['ADMIN', ['overview', 'operations', 'maintenance', 'diagnostics', 'registry'], 'overview'],
    ['FLEET_OPERATOR', ['overview', 'operations'], 'operations'],
    ['MAINTENANCE_ENGINEER', ['overview', 'maintenance'], 'maintenance'],
    ['ROBOTICS_ENGINEER', ['overview', 'diagnostics'], 'diagnostics'],
    ['OBSERVER', ['overview'], 'overview'],
  ])('%s sees %j and lands on %s', (role, views, home) => {
    expect(ids(role)).toEqual(views);
    expect(homeView(role)).toBe(home);
    expect(ids(role)).toContain(homeView(role));
  });

  it('gives the registry to ADMIN only', () => {
    for (const role of [
      'FLEET_OPERATOR',
      'MAINTENANCE_ENGINEER',
      'ROBOTICS_ENGINEER',
      'OBSERVER',
    ]) {
      expect(ids(role)).not.toContain('registry');
    }
  });

  it('gives an unknown role the read-only overview only', () => {
    expect(ids('SUPERUSER')).toEqual(['overview']);
    expect(ids('admin')).toEqual(['overview']);
    expect(homeView('')).toBe('overview');
    expect(isReadOnlyRole('SUPERUSER')).toBe(true);
    expect(isReadOnlyRole('OBSERVER')).toBe(true);
    expect(isReadOnlyRole('ADMIN')).toBe(false);
  });
});
