import type { KeyboardEvent, PointerEvent } from 'react';

import type { Direction } from './heldMotion';

const BUTTONS: readonly { direction: Direction; label: string; arrow: string }[] = [
  { direction: 'forward', label: 'Forward', arrow: '↑' },
  { direction: 'left', label: 'Turn left', arrow: '←' },
  { direction: 'back', label: 'Back', arrow: '↓' },
  { direction: 'right', label: 'Turn right', arrow: '→' },
];

interface DrivePadProps {
  held: ReadonlySet<Direction>;
  press: (input: string, direction: Direction) => void;
  release: (input: string) => void;
}

/** Four buttons to hold, placed like the arrow keys. A click alone moves the robot very little. */
export function DrivePad({ held, press, release }: DrivePadProps) {
  function onPointerDown(event: PointerEvent<HTMLButtonElement>, direction: Direction) {
    if (event.button !== 0) {
      return;
    }
    // Safari does not focus a button by itself.
    event.currentTarget.focus({ preventScroll: true });
    // The release is then received even outside the button. If this throws, nothing moves.
    event.currentTarget.setPointerCapture(event.pointerId);
    press(pointerInput(event), direction);
  }

  function onPointerMove(event: PointerEvent) {
    // While another mouse button is down, letting go of the main one gives no pointerup.
    if ((event.buttons & 1) === 0) {
      release(pointerInput(event));
    }
  }

  function onPointerEnd(event: PointerEvent) {
    release(pointerInput(event));
  }

  function onKeyDown(event: KeyboardEvent, direction: Direction) {
    const isHoldKey = event.key === ' ' || event.key === 'Enter';
    if (!isHoldKey || event.ctrlKey || event.altKey || event.metaKey) {
      return;
    }
    event.preventDefault();
    if (!event.repeat) {
      press(event.code, direction); // The area around the pad sees the key up.
    }
  }

  return (
    <div className="drive-pad">
      {BUTTONS.map(({ direction, label, arrow }) => (
        <button
          key={direction}
          type="button"
          className={`drive-pad__button drive-pad__button--${direction}`}
          data-held={held.has(direction)}
          onPointerDown={(event) => {
            onPointerDown(event, direction);
          }}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerEnd}
          onPointerCancel={onPointerEnd}
          onLostPointerCapture={onPointerEnd}
          onContextMenu={(event) => {
            event.preventDefault();
          }}
          onKeyDown={(event) => {
            onKeyDown(event, direction);
          }}
        >
          <span aria-hidden="true">{arrow}</span> {label}
        </button>
      ))}
    </div>
  );
}

function pointerInput(event: PointerEvent): string {
  return `pointer ${String(event.pointerId)}`;
}
