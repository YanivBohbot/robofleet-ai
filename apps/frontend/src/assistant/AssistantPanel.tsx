import { useEffect, useId, useRef, useState, type SubmitEvent, type KeyboardEvent } from 'react';

import { isUnauthorized } from '../api/http';
import { useAuthedRequest } from '../auth/AuthContext';
import { MAX_MESSAGE_LENGTH, chatErrorMessage, sendChat, type ChatTurn } from './chatApi';

/**
 * Read-only fleet assistant. Answers are rendered as plain text (React escapes them; there is no
 * HTML rendering anywhere), since model output can echo robot payloads and is untrusted.
 */
export function AssistantPanel() {
  const request = useAuthedRequest();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState('');
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const nextId = useRef(1);
  const logRef = useRef<HTMLOListElement>(null);
  const inputId = useId();
  const hintId = useId();

  const trimmed = draft.trim();
  const tooLong = trimmed.length > MAX_MESSAGE_LENGTH;
  const canSend = pendingQuestion === null && trimmed.length > 0 && !tooLong;

  useEffect(() => {
    const log = logRef.current;
    if (log !== null) {
      log.scrollTop = log.scrollHeight;
    }
  }, [turns, pendingQuestion]);

  async function ask() {
    if (!canSend) {
      return;
    }
    const question = trimmed;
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
    void ask();
  }

  function onKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
      event.preventDefault();
      void ask();
    }
  }

  return (
    <section className="panel assistant" aria-labelledby="assistant-title">
      <h2 id="assistant-title" className="panel__title">
        Assistant
      </h2>
      <p className="assistant__scope">
        Answers questions about the fleet from read-only data. It cannot move or stop robots.
      </p>
      <ol className="chat" ref={logRef} aria-live="polite" aria-busy={pendingQuestion !== null}>
        {turns.length === 0 && pendingQuestion === null && (
          <li className="chat__empty">Ask, for example: “Which robot has the lowest battery?”</li>
        )}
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
              {turn.refused === true ? (
                <p className="chat__refused-label">Refused: the assistant cannot control robots</p>
              ) : (
                <span className="visually-hidden">Assistant: </span>
              )}
              <p className="chat__text">{turn.content}</p>
              {turn.toolsUsed !== undefined && turn.toolsUsed.length > 0 && (
                <p className="chat__tools">Data used: {turn.toolsUsed.join(', ')}</p>
              )}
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
              <p className="chat__text">Looking at the fleet data…</p>
            </li>
          </>
        )}
      </ol>
      {error !== null && (
        <p className="form-error" role="alert">
          {error}
        </p>
      )}
      <form className="chat-form" onSubmit={onSubmit}>
        <label htmlFor={inputId} className="field__label">
          Your question
        </label>
        <textarea
          id={inputId}
          className="field__input chat-form__input"
          rows={2}
          value={draft}
          aria-describedby={hintId}
          aria-invalid={tooLong}
          onChange={(event) => {
            setDraft(event.target.value);
          }}
          onKeyDown={onKeyDown}
        />
        <div className="chat-form__row">
          <span id={hintId} className={`chat-form__count${tooLong ? ' is-over' : ''}`}>
            {`${String(trimmed.length)} / ${String(MAX_MESSAGE_LENGTH)}`}
            {tooLong && ' (too long)'}
            <span className="visually-hidden">. Enter sends, Shift+Enter adds a line.</span>
          </span>
          <button className="button button--primary" type="submit" disabled={!canSend}>
            {pendingQuestion === null ? 'Ask' : 'Asking…'}
          </button>
        </div>
      </form>
    </section>
  );
}
