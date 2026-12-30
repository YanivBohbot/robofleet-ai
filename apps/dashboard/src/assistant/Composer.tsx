/**
 * The assistant's question box: a textarea where Enter sends and Shift+Enter adds a line (an IME
 * composition is never sent by its confirming Enter), a character counter near the limit, and
 * the Ask button. The draft itself is owned by the caller (`useAssistantChat`).
 */
import { useId, useRef, type CompositionEvent, type KeyboardEvent, type SubmitEvent } from 'react';

import { MAX_MESSAGE_LENGTH } from './chatApi';

/** The character counter appears from this length on, so it is not noise for short questions. */
const COUNTER_FROM = MAX_MESSAGE_LENGTH - 200;

/**
 * Safari can deliver `compositionend` just before the Enter keydown that confirms an IME
 * candidate, with `isComposing` already false. An Enter this close to the end of a composition
 * confirms the candidate; it does not send (event timestamps, never Date.now()).
 */
const COMPOSITION_GRACE_MS = 50;

function SendIcon() {
  return (
    <svg className="icon" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
      <path d="M3 10 L17 3 L13 17 L10.5 11.5 Z" />
    </svg>
  );
}

interface ComposerProps {
  draft: string;
  busy: boolean;
  onDraftChange: (draft: string) => void;
  onSend: (question: string) => void;
}

export function Composer({ draft, busy, onDraftChange, onSend }: ComposerProps) {
  const formRef = useRef<HTMLFormElement>(null);
  const compositionEndedAt = useRef<number | null>(null);
  const inputId = useId();
  const hintId = useId();
  const trimmed = draft.trim();
  const tooLong = trimmed.length > MAX_MESSAGE_LENGTH;
  const canSend = !busy && trimmed.length > 0 && !tooLong;

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    onSend(draft);
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== 'Enter' || event.shiftKey) {
      return;
    }
    event.preventDefault();
    const ended = compositionEndedAt.current;
    if (
      event.nativeEvent.isComposing ||
      (ended !== null && Math.abs(event.timeStamp - ended) < COMPOSITION_GRACE_MS)
    ) {
      return;
    }
    formRef.current?.requestSubmit();
  }

  function onCompositionEnd(event: CompositionEvent<HTMLTextAreaElement>) {
    compositionEndedAt.current = event.timeStamp;
  }

  return (
    <form className="composer" ref={formRef} onSubmit={onSubmit}>
      <label htmlFor={inputId} className="visually-hidden">
        Your question
      </label>
      <div className={`composer__box${tooLong ? ' is-over' : ''}`}>
        <textarea
          id={inputId}
          className="composer__input"
          rows={1}
          placeholder="Ask about the fleet…"
          value={draft}
          aria-describedby={hintId}
          aria-invalid={tooLong}
          onChange={(event) => {
            onDraftChange(event.target.value);
          }}
          onKeyDown={onKeyDown}
          onCompositionEnd={onCompositionEnd}
        />
        <button className="button button--primary composer__send" type="submit" disabled={!canSend}>
          <SendIcon />
          Ask
        </button>
      </div>
      <p id={hintId} className="composer__hint">
        <span>Enter sends, Shift+Enter adds a line.</span>
        {(trimmed.length >= COUNTER_FROM || tooLong) && (
          <span className={`composer__count num${tooLong ? ' is-over' : ''}`}>
            {`${String(trimmed.length)} / ${String(MAX_MESSAGE_LENGTH)}`}
            {tooLong && ' (too long)'}
          </span>
        )}
      </p>
    </form>
  );
}
