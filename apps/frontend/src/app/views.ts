/**
 * Which views (tabs) each role sees, and where it lands after login.
 *
 * This is presentation only. The backend's RBAC (`@Roles` on every route) is the real enforcement:
 * hiding the Registry tab from a non-admin is a convenience, and POST /api/v1/robots still answers
 * 403 to any role but ADMIN.
 */
export const ROLES = [
  'ADMIN',
  'FLEET_OPERATOR',
  'ROBOTICS_ENGINEER',
  'MAINTENANCE_ENGINEER',
  'OBSERVER',
] as const;
export type Role = (typeof ROLES)[number];

export type ViewId = 'overview' | 'operations' | 'maintenance' | 'diagnostics' | 'registry';

export interface ViewInfo {
  id: ViewId;
  label: string;
}

/** Tab order. */
export const VIEWS: readonly ViewInfo[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'operations', label: 'Operations' },
  { id: 'maintenance', label: 'Maintenance' },
  { id: 'diagnostics', label: 'Diagnostics' },
  { id: 'registry', label: 'Registry' },
];

const VIEWS_BY_ROLE: Record<Role, { views: readonly ViewId[]; home: ViewId }> = {
  ADMIN: {
    views: ['overview', 'operations', 'maintenance', 'diagnostics', 'registry'],
    home: 'overview',
  },
  FLEET_OPERATOR: { views: ['overview', 'operations'], home: 'operations' },
  MAINTENANCE_ENGINEER: { views: ['overview', 'maintenance'], home: 'maintenance' },
  ROBOTICS_ENGINEER: { views: ['overview', 'diagnostics'], home: 'diagnostics' },
  OBSERVER: { views: ['overview'], home: 'overview' },
};

function isRole(role: string): role is Role {
  return (ROLES as readonly string[]).includes(role);
}

/** The views of a role, in tab order. An unknown role gets the least: the read-only overview. */
export function visibleViews(role: string): readonly ViewInfo[] {
  const allowed: readonly ViewId[] = isRole(role) ? VIEWS_BY_ROLE[role].views : ['overview'];
  return VIEWS.filter((view) => allowed.includes(view.id));
}

export function homeView(role: string): ViewId {
  return isRole(role) ? VIEWS_BY_ROLE[role].home : 'overview';
}

/**
 * Whether the role gets the robot controls (missions, emergency stop). Presentation only, like the
 * tabs: the backend answers 403 to any other role.
 */
export function canCommandRobots(role: string): boolean {
  return role === 'ADMIN' || role === 'FLEET_OPERATOR';
}

/** True when the role can only look: no view of its own beyond the overview. */
export function isReadOnlyRole(role: string): boolean {
  return visibleViews(role).length === 1;
}
