import { act, createEvent, fireEvent, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { advance } from '../test/driving';
import {
  button,
  driveControls,
  drivePanel,
  keyDown,
  keyUp,
  moveFocusTo,
  openAndTakeControl,
} from '../test/drivingApp';

vi.mock('../fleet3d/webgl', () => ({ hasWebGL: vi.fn(() => false) }));

const FORWARD = { linear_mps: 0.6, angular_radps: 0 };
const STILL = { linear_mps: 0, angular_radps: 0 };
const FINGER = { pointerId: 7, button: 0, buttons: 1, pointerType: 'touch' };

// jsdom knows no active pointer, so the real one throws.
const capture = vi.fn();

beforeEach(() => {
  capture.mockReset();
  vi.spyOn(Element.prototype, 'setPointerCapture').mockImplementation(capture);
});

afterEach(() => {
  vi.useRealTimers();
});

function hidePage() {
  vi.spyOn(document, 'hidden', 'get').mockReturnValue(true);
  fireEvent(document, new Event('visibilitychange'));
}

describe('hold to move (rule 1)', () => {
  it('drives while an arrow key is held, and stops at once on key up', async () => {
    const { orders, lastOrder } = await openAndTakeControl();
    expect(lastOrder()).toMatchObject({ sequence: 1, ...STILL });
    keyDown('ArrowUp');
    // In the event itself: no clock has moved.
    expect(lastOrder()).toMatchObject({ sequence: 2, ...FORWARD });
    await advance(1_000);
    expect(
      orders()
        .slice(1)
        .every(({ order }) => order.linear_mps === 0.6),
    ).toBe(true);
    expect(orders().length).toBeGreaterThanOrEqual(11);
    keyUp('ArrowUp');
    expect(lastOrder()).toMatchObject(STILL);
    await advance(300);
    expect(lastOrder()).toMatchObject(STILL);
  });

  it('drives and turns together, and opposite keys cancel out', async () => {
    const { lastOrder } = await openAndTakeControl();
    keyDown('ArrowUp');
    keyDown('ArrowLeft');
    expect(lastOrder()).toMatchObject({ linear_mps: 0.6, angular_radps: 1 });
    keyDown('ArrowDown');
    expect(lastOrder()).toMatchObject({ linear_mps: 0, angular_radps: 1 });
    keyUp('ArrowUp');
    expect(lastOrder()).toMatchObject({ linear_mps: -0.6, angular_radps: 1 });
  });

  it.each<[string, (forward: HTMLElement) => void]>([
    ['pointer up', (forward) => fireEvent.pointerUp(forward, { ...FINGER, buttons: 0 })],
    ['pointer cancel', (forward) => fireEvent.pointerCancel(forward, FINGER)],
    ['lost pointer capture', (forward) => fireEvent.lostPointerCapture(forward, FINGER)],
    [
      'the main mouse button up while another one is down',
      (forward) => fireEvent.pointerMove(forward, { ...FINGER, buttons: 2 }),
    ],
    [
      'the focus leaving the controls',
      () => {
        moveFocusTo(button('Emergency stop Robot 1'));
      },
    ],
    ['window blur', () => fireEvent.blur(window)],
    ['the page becoming hidden', hidePage],
  ])('a held button stops at once on %s', async (_name, end) => {
    const { lastOrder } = await openAndTakeControl();
    const forward = button('Forward');
    fireEvent.pointerDown(forward, FINGER);
    expect(lastOrder()).toMatchObject(FORWARD);
    fireEvent.pointerMove(forward, FINGER);
    await advance(500);
    expect(lastOrder()).toMatchObject(FORWARD);
    end(forward);
    expect(lastOrder()).toMatchObject(STILL);
    // The finger is still down: only a new press moves the robot again.
    fireEvent.pointerMove(forward, FINGER);
    await advance(300);
    expect(lastOrder()).toMatchObject(STILL);
  });

  it.each<[string, () => void]>([
    ['window blur', () => fireEvent.blur(window)],
    ['the page becoming hidden', hidePage],
    [
      'the browser menu opened on the note',
      () => fireEvent.contextMenu(screen.getByText('Hold a button or an arrow key to move.')),
    ],
    [
      'the browser menu, although something stops the event',
      () => {
        const stopIt = (event: Event) => {
          event.stopPropagation();
        };
        document.addEventListener('contextmenu', stopIt, { capture: true });
        fireEvent.contextMenu(driveControls());
        document.removeEventListener('contextmenu', stopIt, { capture: true });
      },
    ],
    [
      'the focus leaving the controls',
      () => {
        moveFocusTo(button('Emergency stop Robot 1'));
        moveFocusTo(driveControls());
      },
    ],
  ])('a key held through %s moves nothing until it is pressed again', async (_name, leave) => {
    const { lastOrder } = await openAndTakeControl();
    keyDown('ArrowUp');
    expect(lastOrder()).toMatchObject(FORWARD);
    leave();
    expect(lastOrder()).toMatchObject(STILL);
    keyDown('ArrowUp', { repeat: true });
    await advance(300);
    expect(lastOrder()).toMatchObject(STILL);
    keyUp('ArrowUp');
    keyDown('ArrowUp');
    expect(lastOrder()).toMatchObject(FORWARD);
  });

  it('follows two fingers one by one, and ignores the other mouse buttons', async () => {
    const { lastOrder } = await openAndTakeControl();
    fireEvent.pointerDown(button('Forward'), { ...FINGER, button: 2, buttons: 2 });
    expect(lastOrder()).toMatchObject(STILL);
    fireEvent.pointerDown(button('Forward'), FINGER);
    fireEvent.pointerDown(button('Turn right'), { ...FINGER, pointerId: 8 });
    expect(lastOrder()).toMatchObject({ linear_mps: 0.6, angular_radps: -1 });
    fireEvent.pointerUp(button('Forward'), { ...FINGER, buttons: 0 });
    expect(lastOrder()).toMatchObject({ linear_mps: 0, angular_radps: -1 });
  });

  it.each([
    ['Space', ' '],
    ['Enter', 'Enter'],
  ])('holds a button with %s', async (code, key) => {
    const { lastOrder } = await openAndTakeControl();
    moveFocusTo(button('Back'));
    keyDown(code, { key });
    expect(lastOrder()).toMatchObject({ linear_mps: -0.6, angular_radps: 0 });
    keyUp(code, { key });
    expect(lastOrder()).toMatchObject(STILL);
    keyDown(code, { key, repeat: true });
    expect(lastOrder()).toMatchObject(STILL);
  });

  it('does not move without the pointer capture, which guarantees the end', async () => {
    const { lastOrder } = await openAndTakeControl();
    fireEvent.pointerDown(button('Forward'), FINGER);
    expect(capture).toHaveBeenCalledWith(7);
    fireEvent.pointerUp(button('Forward'), { ...FINGER, buttons: 0 });
    capture.mockImplementation(() => {
      throw new DOMException('No active pointer.', 'NotFoundError');
    });
    const ignoreError = (event: ErrorEvent) => {
      event.preventDefault();
    };
    window.addEventListener('error', ignoreError);
    fireEvent.pointerDown(button('Forward'), FINGER);
    window.removeEventListener('error', ignoreError);
    expect(lastOrder()).toMatchObject(STILL);
  });

  it('opens no context menu on a long press', async () => {
    await openAndTakeControl();
    expect(fireEvent.contextMenu(button('Forward'))).toBe(false);
  });
});

describe('keys only inside the drive controls (rule 2)', () => {
  it('gets the focus with the control, and says when it is lost', async () => {
    await openAndTakeControl();
    expect(document.activeElement).toBe(driveControls());
    expect(drivePanel().textContent).toContain('Hold a button or an arrow key to move.');
    moveFocusTo(button('Emergency stop Robot 1'));
    expect(drivePanel().textContent).toContain('The arrow keys are off.');
    moveFocusTo(button('Turn left'));
    expect(drivePanel().textContent).toContain('Hold a button or an arrow key to move.');
  });

  it('leaves the arrows to the rest of the page', async () => {
    const { orders } = await openAndTakeControl();
    for (const element of [screen.getByRole('tab', { name: 'Overview' }), document.body]) {
      const event = createEvent.keyDown(element, { code: 'ArrowUp', key: 'ArrowUp' });
      act(() => {
        element.dispatchEvent(event);
      });
      expect(event.defaultPrevented).toBe(false);
    }
    await advance(300);
    expect(orders().every(({ order }) => order.linear_mps === 0)).toBe(true);
  });

  it('does not let the page scroll, also when the key repeats', async () => {
    await openAndTakeControl();
    expect(keyDown('ArrowDown')).toBe(false);
    expect(keyDown('ArrowDown', { repeat: true })).toBe(false);
    expect(keyDown('Tab')).toBe(true);
  });

  it.each(['ctrlKey', 'altKey', 'metaKey'])('ignores the arrows with %s', async (modifier) => {
    const { lastOrder } = await openAndTakeControl();
    expect(keyDown('ArrowUp', { [modifier]: true })).toBe(true);
    expect(lastOrder()).toMatchObject(STILL);
    // A modifier pressed while driving stops too.
    keyDown('ArrowUp');
    expect(lastOrder()).toMatchObject(FORWARD);
    keyDown('ControlLeft', { [modifier]: true });
    expect(lastOrder()).toMatchObject(STILL);
  });
});
