/**
 * The items of the assistant's conversation list: a finished turn (user or assistant) and the
 * pending exchange (the question, then a bubble with the live progress line). Every text is
 * rendered as plain text (React escapes it; there is no HTML rendering anywhere), since model
 * output can echo robot payloads and is untrusted.
 */
import { outcomeLine, type ChatTurn } from './chatApi';

export function AssistantGlyph() {
  return (
    <svg className="chat__avatar" viewBox="0 0 24 24" aria-hidden="true" focusable="false">
      <circle cx="12" cy="12" r="11" className="chat__avatar-disc" />
      <circle cx="12" cy="12" r="5.5" className="chat__avatar-mark" />
      <path d="M12 6.5 L16.5 12 L12 10.2 L7.5 12 Z" className="chat__avatar-nose" />
    </svg>
  );
}

/** The server's outcome of a decision, as a fixed line above the model's reply (ADR-0020). */
function OutcomeStatus({ turn }: { turn: ChatTurn }) {
  const line = outcomeLine(turn.outcome ?? null);
  return <p className={`chat__outcome badge badge--${line.tone}`}>{line.text}</p>;
}

function UserTurn({ text }: { text: string }) {
  return (
    <li className="chat__turn chat__turn--user">
      <span className="visually-hidden">You: </span>
      <p className="chat__text">{text}</p>
    </li>
  );
}

export function TurnItem({ turn }: { turn: ChatTurn }) {
  if (turn.role === 'user') {
    return <UserTurn text={turn.content} />;
  }
  const refused = turn.refused === true;
  return (
    <li
      className={`chat__turn chat__turn--assistant${refused ? ' chat__turn--refused' : ''}`}
      data-refused={refused ? 'true' : 'false'}
    >
      <AssistantGlyph />
      <div className="chat__bubble">
        {refused ? (
          <p className="chat__refused-label">Refused: the assistant cannot control robots</p>
        ) : (
          <span className="visually-hidden">Assistant: </span>
        )}
        {turn.outcome !== undefined && <OutcomeStatus turn={turn} />}
        <p className="chat__text">{turn.content}</p>
        {turn.toolsUsed !== undefined && turn.toolsUsed.length > 0 && (
          <p className="chat__tools">Data used: {turn.toolsUsed.join(', ')}</p>
        )}
      </div>
    </li>
  );
}

/**
 * The question being answered and its waiting bubble. The progress line is hidden from assistive
 * technology once set: the panel's status region announces it, so it is read once.
 */
export function PendingTurn({ question, progress }: { question: string; progress: string | null }) {
  return (
    <>
      <UserTurn text={question} />
      <li className="chat__turn chat__turn--assistant chat__turn--pending">
        <AssistantGlyph />
        <div className="chat__bubble">
          <span className="typing" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
          <span className="chat__thinking" aria-hidden={progress !== null}>
            {progress ?? 'Reading the fleet data…'}
          </span>
        </div>
      </li>
    </>
  );
}
