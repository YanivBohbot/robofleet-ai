import { useId } from 'react';

/**
 * A stylised warehouse AMR (autonomous mobile robot) carrying a tote, drawn for this app in a
 * three-quarter view: chassis, bumper, light strip, lidar puck with its scan arcs, and the floor
 * tape it follows. Decoration only (aria-hidden): the numbers beside it carry the information.
 * Rounded corners come from a stroke in the face colour with round joins.
 */
export function AmrIllustration({ className = 'amr' }: { className?: string }) {
  // Gradient ids must be unique per instance.
  const id = useId().replace(/:/g, '');
  const g = (name: string) => `${id}-${name}`;
  const url = (name: string) => `url(#${g(name)})`;

  return (
    <svg className={className} viewBox="0 0 320 240" aria-hidden="true" focusable="false">
      <defs>
        <linearGradient id={g('top')} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#ffffff" />
          <stop offset="1" stopColor="#dfe6fb" />
        </linearGradient>
        <linearGradient id={g('left')} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#c7d3f6" />
          <stop offset="1" stopColor="#a6b6e6" />
        </linearGradient>
        <linearGradient id={g('right')} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#8fa3df" />
          <stop offset="1" stopColor="#6c82c9" />
        </linearGradient>
        <linearGradient id={g('tote')} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#ffd88a" />
          <stop offset="1" stopColor="#f4b43f" />
        </linearGradient>
        <linearGradient id={g('tote-side')} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="#f2a93a" />
          <stop offset="1" stopColor="#d98a1e" />
        </linearGradient>
        <radialGradient id={g('shadow')} cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#020a2e" stopOpacity="0.55" />
          <stop offset="1" stopColor="#020a2e" stopOpacity="0" />
        </radialGradient>
        <radialGradient id={g('glow')} cx="0.5" cy="0.5" r="0.5">
          <stop offset="0" stopColor="#7ff0ff" stopOpacity="0.9" />
          <stop offset="1" stopColor="#7ff0ff" stopOpacity="0" />
        </radialGradient>
      </defs>

      {/* Floor tape the robot follows, and a waypoint ahead of it. */}
      <path
        d="M8 214 C 80 236, 210 232, 312 176"
        fill="none"
        stroke="#ffd36b"
        strokeOpacity="0.55"
        strokeWidth="3"
        strokeDasharray="10 8"
        strokeLinecap="round"
      />
      <ellipse
        cx="292"
        cy="186"
        rx="12"
        ry="4.5"
        fill="none"
        stroke="#ffffff"
        strokeOpacity="0.5"
        strokeWidth="2"
      />
      <ellipse cx="292" cy="186" rx="4" ry="1.6" fill="#ffffff" fillOpacity="0.7" />

      {/* Lidar scan arcs. */}
      <g fill="none" stroke="#9fe8ff" strokeLinecap="round">
        <path d="M250 104 A 44 18 0 0 1 272 128" strokeOpacity="0.55" strokeWidth="2" />
        <path d="M262 88 A 70 28 0 0 1 298 128" strokeOpacity="0.35" strokeWidth="2" />
        <path d="M274 72 A 96 38 0 0 1 318 126" strokeOpacity="0.18" strokeWidth="2" />
      </g>

      <ellipse cx="170" cy="200" rx="128" ry="26" fill={url('shadow')} />

      {/* Wheels peeking out under the chassis. */}
      <ellipse cx="98" cy="170" rx="11" ry="6" fill="#0b1640" />
      <ellipse cx="236" cy="170" rx="11" ry="6" fill="#0b1640" />
      <ellipse cx="168" cy="198" rx="12" ry="6" fill="#0b1640" />

      {/* Chassis: left face, right face, top. */}
      <g strokeLinejoin="round" strokeWidth="10">
        <path d="M70 120 L170 158 L170 192 L70 154 Z" fill={url('left')} stroke="#b7c5ee" />
        <path d="M170 158 L270 118 L270 152 L170 192 Z" fill={url('right')} stroke="#7d92d4" />
        <path d="M70 120 L170 80 L270 118 L170 158 Z" fill={url('top')} stroke="#eef2fd" />
      </g>
      {/* Bumper. */}
      <path
        d="M68 148 L170 187 L272 146"
        fill="none"
        stroke="#1a2a66"
        strokeWidth="6"
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      {/* Light strip on the front face. */}
      <ellipse cx="220" cy="153" rx="46" ry="16" fill={url('glow')} opacity="0.55" />
      <path d="M186 168 L254 141" stroke="#7ff0ff" strokeWidth="4.5" strokeLinecap="round" />
      {/* Side vent. */}
      <path
        d="M98 142 L132 155 M98 134 L132 147"
        stroke="#8a9cd6"
        strokeWidth="2.5"
        strokeLinecap="round"
      />

      {/* Tote on the lift deck. */}
      <g strokeLinejoin="round" strokeWidth="5">
        <path d="M108 74 L152 92 L152 122 L108 104 Z" fill={url('tote-side')} stroke="#e39a2b" />
        <path d="M152 92 L198 74 L198 104 L152 122 Z" fill={url('tote')} stroke="#f6be55" />
        <path d="M108 74 L152 56 L198 74 L152 92 Z" fill="#ffe3a6" stroke="#ffe3a6" />
      </g>
      <path d="M118 76 L152 63 L188 76 L152 89 Z" fill="#c9821c" opacity="0.55" />
      <path
        d="M160 101 L190 89 M160 110 L190 98"
        stroke="#ffffff"
        strokeOpacity="0.55"
        strokeWidth="2.5"
        strokeLinecap="round"
      />

      {/* Lidar puck. */}
      <g>
        <path d="M209 112 L209 124 A 14 5.5 0 0 0 237 124 L237 112 Z" fill="#14205a" />
        <ellipse cx="223" cy="112" rx="14" ry="5.5" fill="#2a3a86" />
        <path d="M211 119 A 12 4.6 0 0 0 235 119" fill="none" stroke="#7ff0ff" strokeWidth="2" />
        <ellipse cx="223" cy="111" rx="5" ry="2" fill="#9fe8ff" opacity="0.8" />
      </g>
    </svg>
  );
}
