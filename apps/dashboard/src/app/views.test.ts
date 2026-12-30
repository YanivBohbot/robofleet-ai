import { describe, expect, it } from 'vitest';

import { canCommandRobots, homeView, isReadOnlyRole, visibleViews } from './views';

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

  it('gives the robot controls to ADMIN and FLEET_OPERATOR only', () => {
    expect(canCommandRobots('ADMIN')).toBe(true);
    expect(canCommandRobots('FLEET_OPERATOR')).toBe(true);
    for (const role of ['ROBOTICS_ENGINEER', 'MAINTENANCE_ENGINEER', 'OBSERVER', 'admin', '']) {
      expect(canCommandRobots(role)).toBe(false);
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
