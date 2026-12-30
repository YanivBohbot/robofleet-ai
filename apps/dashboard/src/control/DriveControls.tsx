import { useEffect, useRef } from 'react';

import type { Motion } from '../api/manualControl';
import { DrivePad } from './DrivePad';
import { useHeldMotion } from './useHeldMotion';

interface DriveControlsProps {
  /** The robot's name. */
  robot: string;
  onMotion: (motion: Motion) => void;
  onRelease: () => void;
}

/** In the page only while someone drives: nothing stays held from one session to the next. */
export function DriveControls({ robot, onMotion, onRelease }: DriveControlsProps) {
  const area = useRef<HTMLDivElement>(null);
  const { held, hasFocus, press, release, areaHandlers } = useHeldMotion(onMotion);

  // The arrow keys work as soon as control is taken: the button that had the focus is gone. If the
  // operator is already somewhere else, for example on the emergency stop, the focus stays there.
  useEffect(() => {
    if (document.activeElement === document.body) {
      area.current?.focus({ preventScroll: true });
    }
  }, []);

  return (
    <div
      ref={area}
      className="drive-controls"
      role="group"
      aria-label={`Drive controls of ${robot}`}
      tabIndex={-1}
      {...areaHandlers}
    >
      <DrivePad held={held} press={press} release={release} />
      <p className={hasFocus ? 'drive-note' : 'drive-note drive-note--warn'}>
        {hasFocus
          ? 'Hold a button or an arrow key to move.'
          : 'The arrow keys are off. Click here to use them.'}
      </p>
      <button type="button" className="button" onClick={onRelease}>
        Release control
      </button>
      <p className="drive-note">
        After a release, {robot} goes back to its patrol, or to its dock if its battery is low. If
        you choose another robot or another tab, it stops by itself after 0.3 s and waits there.
      </p>
    </div>
  );
}
