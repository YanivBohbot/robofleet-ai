/**
 * Line icons drawn for this app: 24 x 24 grid, 1.8 stroke, round caps. Decorative only: every
 * icon sits next to a text label, so they are all aria-hidden.
 */
export type IconName =
  | 'signal'
  | 'battery'
  | 'route'
  | 'bolt'
  | 'alert'
  | 'clock'
  | 'battery-low'
  | 'thermometer'
  | 'status'
  | 'check'
  | 'cross'
  | 'bang'
  | 'chat';

const PATHS: Record<IconName, string> = {
  signal: 'M5 18v-3M9.5 18v-6M14 18V9M18.5 18V6',
  battery:
    'M4 8.5h13.5a1.5 1.5 0 0 1 1.5 1.5v4a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 14v-4A1.5 1.5 0 0 1 4 8.5ZM21.5 10.5v3M6 11.5v1M9.5 11.5v1M13 11.5v1',
  route:
    'M6 19a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM18 9a2 2 0 1 0 0-4 2 2 0 0 0 0 4ZM8 17h7.5a3 3 0 0 0 0-6h-7a3 3 0 0 1 0-6H16',
  bolt: 'M13 3 5.5 13.5H12L11 21l7.5-10.5H12L13 3Z',
  alert: 'M12 4 2.8 19.5h18.4L12 4ZM12 10v4.5M12 17.2v.3',
  clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7.5V12l3 2',
  'battery-low':
    'M4 8.5h13.5a1.5 1.5 0 0 1 1.5 1.5v4a1.5 1.5 0 0 1-1.5 1.5H4A1.5 1.5 0 0 1 2.5 14v-4A1.5 1.5 0 0 1 4 8.5ZM21.5 10.5v3M6 11.5v1',
  thermometer: 'M10 13.5V5a2 2 0 1 1 4 0v8.5a4 4 0 1 1-4 0ZM12 9v6',
  status: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 8v4.5M12 15.8v.2',
  check: 'M5 12.5 10 17.5 19 7.5',
  cross: 'M7 7l10 10M17 7 7 17',
  bang: 'M12 6v8M12 17.8v.2',
  chat: 'M5 5h14a1.5 1.5 0 0 1 1.5 1.5v9A1.5 1.5 0 0 1 19 17h-8l-4.5 3.5V17H5a1.5 1.5 0 0 1-1.5-1.5v-9A1.5 1.5 0 0 1 5 5Z',
};

export function Icon({ name, className = 'ico' }: { name: IconName; className?: string }) {
  return (
    <svg
      className={className}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.8}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d={PATHS[name]} />
    </svg>
  );
}
