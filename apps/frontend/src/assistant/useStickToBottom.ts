/**
 * Keeps a scrolling log on its latest line, for the assistant's conversation: it jumps to the end
 * when `deps` change (instant, so it never animates, reduced motion included), and when the box
 * is resized (the panel shrinks when the robot detail above it grows), unless the reader has
 * scrolled up to read older lines.
 */
import { useEffect, useRef, type DependencyList, type RefObject } from 'react';

/** Within this many pixels of the end, the reader counts as "at the end". */
const PINNED_SLACK_PX = 24;

export function useStickToBottom(bodyRef: RefObject<HTMLElement | null>, deps: DependencyList) {
  const pinnedToEnd = useRef(true);

  useEffect(() => {
    const body = bodyRef.current;
    if (body !== null) {
      body.scrollTop = body.scrollHeight;
      pinnedToEnd.current = true;
    }
    // The caller's deps say when new content arrived; the ref itself never changes.
  }, deps);

  useEffect(() => {
    const body = bodyRef.current;
    if (body === null || typeof ResizeObserver === 'undefined') {
      return undefined;
    }
    const onScroll = () => {
      pinnedToEnd.current =
        body.scrollHeight - body.scrollTop - body.clientHeight < PINNED_SLACK_PX;
    };
    const observer = new ResizeObserver(() => {
      if (pinnedToEnd.current) {
        body.scrollTop = body.scrollHeight;
      }
    });
    observer.observe(body);
    body.addEventListener('scroll', onScroll, { passive: true });
    return () => {
      observer.disconnect();
      body.removeEventListener('scroll', onScroll);
    };
  }, [bodyRef]);
}
