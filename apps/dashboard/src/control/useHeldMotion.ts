import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type FocusEvent,
  type KeyboardEvent,
} from 'react';

import type { Motion } from '../api/manualControl';
import { directionOfArrow, motionOf, type Direction } from './heldMotion';

const NOTHING_HELD: ReadonlySet<Direction> = new Set();

/**
 * What the operator holds right now: arrow keys, and the hold buttons through `press` and `release`.
 * `input` names one key or one finger, so that two of them are released one by one. `onMotion` is
 * called in the event itself, before any render. It must be stable.
 */
export function useHeldMotion(onMotion: (motion: Motion) => void) {
  const inputs = useRef(new Map<string, Direction>());
  const [held, setHeld] = useState(NOTHING_HELD);
  const [hasFocus, setHasFocus] = useState(false);

  const update = useCallback(() => {
    const directions = new Set(inputs.current.values());
    onMotion(motionOf(directions));
    setHeld(directions);
  }, [onMotion]);

  const press = useCallback(
    (input: string, direction: Direction) => {
      inputs.current.set(input, direction);
      update();
    },
    [update],
  );

  const release = useCallback(
    (input: string) => {
      if (inputs.current.delete(input)) {
        update();
      }
    },
    [update],
  );

  const releaseAll = useCallback(() => {
    inputs.current.clear();
    update();
  }, [update]);

  // The page does not receive the key up of a key released elsewhere, or in the browser's own menu.
  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.hidden) {
        releaseAll();
      }
    };
    window.addEventListener('blur', releaseAll);
    window.addEventListener('contextmenu', releaseAll, { capture: true });
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      window.removeEventListener('blur', releaseAll);
      window.removeEventListener('contextmenu', releaseAll, { capture: true });
      document.removeEventListener('visibilitychange', onVisibilityChange);
      releaseAll();
    };
  }, [releaseAll]);

  /** For the element around all the drive controls: outside it, the arrow keys do nothing. */
  const areaHandlers = {
    onKeyDown(event: KeyboardEvent) {
      if (event.ctrlKey || event.altKey || event.metaKey) {
        // A shortcut can open something else, and macOS sends no key up while Cmd is down.
        releaseAll();
        return;
      }
      const direction = directionOfArrow(event.code);
      if (direction === undefined) {
        return;
      }
      event.preventDefault(); // Also when it repeats: the page must not scroll.
      if (!event.repeat) {
        press(event.code, direction);
      }
    },
    onKeyUp(event: KeyboardEvent) {
      release(event.code);
    },
    onFocus() {
      setHasFocus(true);
    },
    onBlur(event: FocusEvent) {
      if (!event.currentTarget.contains(event.relatedTarget)) {
        setHasFocus(false);
        releaseAll();
      }
    },
  };

  return { held, hasFocus, press, release, areaHandlers };
}
