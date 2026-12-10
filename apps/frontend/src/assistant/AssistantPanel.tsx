import {
  useEffect,
  useId,
  useRef,
  useState,
  type CompositionEvent,
  type KeyboardEvent,
  type SubmitEvent,
} from 'react';

import { isUnauthorized } from '../api/http';
import { useAuthedRequest } from '../auth/AuthContext';
import { MAX_MESSAGE_LENGTH, chatErrorMessage, sendChat, type ChatTurn } from './chatApi';

/** Starting points shown while the conversation is empty. Clicking one sends it at once. */
export const SUGGESTED_QUESTIONS = [
  'Which robot has the lowest battery?',
  'Which robots are moving?',
  'Is any robot in error?',
] as const;

/** The character counter appears from this length on, so it is not noise for short questions. */
const COUNTER_FROM = MAX_MESSAGE_LENGTH - 200;

/**
 * Safari can deliver `compositionend` just before the Enter keydown that confirms an IME
 * candidate, with `isComposing` already false. An Enter this close to the end of a composition
 * confirms the candidate; it does not send (event timestamps, never Date.now()).
 */
const COMPOSITION_GRACE_MS = 50;

function AssistantGlyph() {
  return (
    <svg className="chat__avatar" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="12" cy="12" r="11" className="chat__avatar-disc" />
      <circle cx="12" cy="12" r="5.5" className="chat__avatar-mark" />
      <path d="M12 6.5 L16.5 12 L12 10.2 L7.5 12 Z" className="chat__avatar-nose" />
    </svg>
  );
}

function SendIcon() {
  return (
    <svg className="icon" viewBox="0 0 20 20" aria-hidden="true" focusable="false">
      <path d="M3 10 L17 3 L13 17 L10.5 11.5 Z" />
    </svg>
  );
}

/**
 * Read-only fleet assistant. Answers are rendered as plain text (React escapes them; there is no
 * HTML rendering anywhere), since model output can echo robot payloads and is untrusted. The
 * conversation lives in component state for the session only: it is never persisted.
 */
export function AssistantPanel() {
  const request = useAuthedRequest();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState('');
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const nextId = useRef(1);
  const bodyRef = useRef<HTMLDivElement>(null);
  const formRef = useRef<HTMLFormElement>(null);
  const compositionEndedAt = useRef<number | null>(null);
  const pinnedToEnd = useRef(true);
  const inputId = useId();
  const hintId = useId();

  const trimmed = draft.trim();
  const tooLong = trimmed.length > MAX_MESSAGE_LENGTH;
  const busy = pendingQuestion !== null;
  const canSend = !busy && trimmed.length > 0 && !tooLong;
  const empty = turns.length === 0 && !busy;

  // Keep the latest message in view. Instant, so it never animates (reduced motion included).
  useEffect(() => {
    const body = bodyRef.current;
    if (body !== null) {
      body.scrollTop = body.scrollHeight;
      pinnedToEnd.current = true;
    }
  }, [turns, pendingQuestion, error]);

  // The panel shrinks when the robot detail above it grows: stay on the latest message, unless
  // the reader has scrolled up to read older ones.
  useEffect(() => {
    const body = bodyRef.current;
    if (body === null || typeof ResizeObserver === 'undefined') {
      return undefined;
    }
    const onScroll = () => {
      pinnedToEnd.current = body.scrollHeight - body.scrollTop - body.clientHeight < 24;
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
  }, []);

  async function ask(rawQuestion: string) {
    const question = rawQuestion.trim();
    if (busy || question.length === 0 || question.length > MAX_MESSAGE_LENGTH) {
      return;
    }
    setPendingQuestion(question);
    setError(null);
    setDraft('');
    try {
      const answer = await sendChat(request, question, turns);
      const userId = nextId.current++;
      const answerId = nextId.current++;
      setTurns((previous) => [
        ...previous,
        { id: userId, role: 'user', content: question },
        {
          id: answerId,
          role: 'assistant',
          content: answer.answer,
          refused: answer.refused,
          toolsUsed: answer.tools_used,
        },
      ]);
    } catch (caught) {
      if (isUnauthorized(caught)) {
        // The session has ended and the login screen replaces this panel.
        return;
      }
      setError(chatErrorMessage(caught));
      // Give the question back, so it can be sent again.
      setDraft(question);
    } finally {
      setPendingQuestion(null);
    }
  }

  function onSubmit(event: SubmitEvent<HTMLFormElement>) {
    event.preventDefault();
    void ask(draft);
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

  function newConversation() {
    setTurns([]);
    setError(null);
  }

  return (
    <section className="panel assistant" aria-labelledby="assistant-title">
      <div className="panel__head">
        <h2 id="assistant-title" className="panel__title">
          Assistant
        </h2>
        <span className="tag" title="It reads fleet data and cannot command robots.">
          Read-only
        </span>
        {turns.length > 0 && (
          <button
            type="button"
            className="button button--quiet button--small panel__head-end"
            disabled={busy}
            onClick={newConversation}
          >
            New conversation
          </button>
        )}
      </div>

      <div className="chat-body" ref={bodyRef}>
        {empty && (
          <div className="chat-intro">
            <p className="chat-intro__lead">
              Ask about the fleet in plain words. Answers come from the same read-only live data as
              this page. The assistant cannot move or stop robots.
            </p>
            <p className="chat-intro__label" id={`${inputId}-suggestions`}>
              Try one of these
            </p>
            <ul className="suggestions" aria-labelledby={`${inputId}-suggestions`}>
              {SUGGESTED_QUESTIONS.map((question) => (
                <li key={question}>
                  <button
                    type="button"
                    className="suggestion"
                    onClick={() => {
                      void ask(question);
                    }}
                  >
                    {question}
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}
        <ol
          className="chat"
          aria-label="Conversation"
          aria-live="polite"
          aria-relevant="additions"
          aria-busy={busy}
        >
          {turns.map((turn) =>
            turn.role === 'user' ? (
              <li key={turn.id} className="chat__turn chat__turn--user">
                <span className="visually-hidden">You: </span>
                <p className="chat__text">{turn.content}</p>
              </li>
            ) : (
              <li
                key={turn.id}
                className={`chat__turn chat__turn--assistant${turn.refused === true ? ' chat__turn--refused' : ''}`}
                data-refused={turn.refused === true ? 'true' : 'false'}
              >
                <AssistantGlyph />
                <div className="chat__bubble">
                  {turn.refused === true ? (
                    <p className="chat__refused-label">
                      Refused: the assistant cannot control robots
                    </p>
                  ) : (
                    <span className="visually-hidden">Assistant: </span>
                  )}
                  <p className="chat__text">{turn.content}</p>
                  {turn.toolsUsed !== undefined && turn.toolsUsed.length > 0 && (
                    <p className="chat__tools">Data used: {turn.toolsUsed.join(', ')}</p>
                  )}
                </div>
              </li>
            ),
          )}
          {pendingQuestion !== null && (
            <>
              <li className="chat__turn chat__turn--user">
                <span className="visually-hidden">You: </span>
                <p className="chat__text">{pendingQuestion}</p>
              </li>
              <li className="chat__turn chat__turn--assistant chat__turn--pending">
                <AssistantGlyph />
                <div className="chat__bubble">
                  <span className="typing" aria-hidden="true">
                    <span />
                    <span />
                    <span />
                  </span>
                  <span className="chat__thinking">Reading the fleet data…</span>
                </div>
              </li>
            </>
          )}
        </ol>
      </div>

      {error !== null && (
        <p className="chat-error" role="alert">
          {error}
        </p>
      )}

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
              setDraft(event.target.value);
            }}
            onKeyDown={onKeyDown}
            onCompositionEnd={onCompositionEnd}
          />
          <button
            className="button button--primary composer__send"
            type="submit"
            disabled={!canSend}
          >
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
    </section>
  );
}
