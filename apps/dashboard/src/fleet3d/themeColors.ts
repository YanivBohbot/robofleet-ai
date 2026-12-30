/**
 * Scene colours read from the dashboard's CSS tokens (styles.css), so the 3D view uses exactly the
 * 2D map's palette and follows the light or dark theme. Each token is resolved by the browser on a
 * probe element (`color: var(--token)` computes `light-dark()` to one rgb() value), so nothing is
 * copied. Re-read when the colour scheme changes.
 */
export const THEME_TOKENS = {
  background: '--panel',
  floor: '--map-floor',
  grid: '--map-grid',
  gridMajor: '--map-grid-major',
  tape: '--map-tape',
  mark: '--map-mark',
  ink: '--ink',
  inkMuted: '--ink-muted',
  focus: '--focus',
  accent: '--accent',
  active: '--tone-active',
  ok: '--tone-ok',
  warn: '--tone-warn',
  critical: '--tone-critical',
  neutral: '--tone-neutral',
} as const;

export type ThemeColors = Record<keyof typeof THEME_TOKENS, string>;

/** Light-theme values, used only if a token cannot be resolved. */
const FALLBACK: ThemeColors = {
  background: '#fafbfa',
  floor: '#f4f6f3',
  grid: '#e3e8e5',
  gridMajor: '#c8d0cf',
  tape: '#c28f1f',
  mark: '#5b686e',
  ink: '#172126',
  inkMuted: '#4f5d64',
  focus: '#1b5ea6',
  accent: '#1b5ea6',
  active: '#1b5ea6',
  ok: '#1f7a4a',
  warn: '#9a5b00',
  critical: '#b3261e',
  neutral: '#69777e',
};

export function readThemeColors(host: HTMLElement): ThemeColors {
  const probe = document.createElement('span');
  probe.hidden = true;
  host.appendChild(probe);
  try {
    const colors = { ...FALLBACK };
    for (const key of Object.keys(THEME_TOKENS) as (keyof ThemeColors)[]) {
      probe.style.color = '';
      probe.style.color = `var(${THEME_TOKENS[key]})`;
      const resolved = getComputedStyle(probe).color;
      if (resolved.startsWith('rgb')) {
        colors[key] = resolved;
      }
    }
    return colors;
  } finally {
    probe.remove();
  }
}
