/**
 * Read-only fleet assistant panel: the layout of the conversation (state and actions in
 * `useAssistantChat.ts`, turns in `ChatTurns.tsx`, the question box in `Composer.tsx`). Answers
 * are plain text, never HTML: model output can echo robot payloads and is untrusted.
 *
 * Maintenance copilot (ADR-0020): a proposed work order is shown as a card at the end of the log
 * until the user approves or rejects it.
 *
 * Live progress: while a question runs, the stream's tool events set one line in the pending
 * bubble, announced by a status region outside the conversation list (that list is aria-busy
 * while waiting, which may hold its announcements). The final answer replaces the line.
 */
import { useId, useRef } from 'react';

import { useAuth } from '../auth/AuthContext';
import { canApprove } from './chatApi';
import { PendingTurn, TurnItem } from './ChatTurns';
import { Composer } from './Composer';
import { ProposalCard } from './ProposalCard';
import { useAssistantChat } from './useAssistantChat';
import { useStickToBottom } from './useStickToBottom';

/** Starting points shown while the conversation is empty. Clicking one sends it at once. */
export const SUGGESTED_QUESTIONS = [
  'Which robot has the lowest battery?',
  'Which robots are moving?',
  'Is any robot in error?',
] as const;

export function AssistantPanel() {
  const { session } = useAuth();
  const chat = useAssistantChat();
  const { turns, pendingQuestion, progress, proposal, error, retryQuestion, busy } = chat;
  const bodyRef = useRef<HTMLDivElement>(null);
  const suggestionsId = useId();
  const empty = turns.length === 0 && !busy && proposal === null;
  useStickToBottom(bodyRef, [turns, pendingQuestion, proposal, error]);

  const send = (question: string) => {
    void chat.ask(question);
  };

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
            onClick={chat.newConversation}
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
            <p className="chat-intro__label" id={suggestionsId}>
              Try one of these
            </p>
            <ul className="suggestions" aria-labelledby={suggestionsId}>
              {SUGGESTED_QUESTIONS.map((question) => (
                <li key={question}>
                  <button
                    type="button"
                    className="suggestion"
                    onClick={() => {
                      send(question);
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
          {turns.map((turn) => (
            <TurnItem key={turn.id} turn={turn} />
          ))}
          {pendingQuestion !== null && (
            <PendingTurn question={pendingQuestion} progress={progress} />
          )}
          {proposal !== null && (
            <ProposalCard
              key={proposal.interrupt_id}
              proposal={proposal}
              mayApprove={canApprove(session?.role)}
              deciding={chat.deciding}
              disabled={pendingQuestion !== null}
              onDecide={(decision) => {
                void chat.decide(decision);
              }}
            />
          )}
        </ol>
        {/*
          Mounted empty with the question, so each later line is announced; gone with it.
          role="status" implies polite and atomic: both are also spelled out for older readers.
        */}
        {pendingQuestion !== null && (
          <p className="visually-hidden" role="status" aria-live="polite" aria-atomic="true">
            {progress ?? ''}
          </p>
        )}
      </div>

      {error !== null && (
        <div className="chat-error-row">
          <p className="chat-error" role="alert">
            {error}
          </p>
          {retryQuestion !== null && (
            <button
              type="button"
              className="button button--small"
              disabled={busy}
              onClick={() => {
                send(retryQuestion);
              }}
            >
              Try again
            </button>
          )}
        </div>
      )}

      <Composer draft={chat.draft} busy={busy} onDraftChange={chat.setDraft} onSend={send} />
    </section>
  );
}
