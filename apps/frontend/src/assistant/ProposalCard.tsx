import { useId } from 'react';

import type { NeedsApproval, ProposalPriority } from '../api/types';
import type { Decision } from './chatApi';

const PRIORITY_BADGE: Record<ProposalPriority, { label: string; tone: string }> = {
  low: { label: 'Low priority', tone: 'neutral' },
  medium: { label: 'Medium priority', tone: 'warn' },
  high: { label: 'High priority', tone: 'critical' },
};

interface ProposalCardProps {
  proposal: NeedsApproval;
  /** Cosmetic: the fleet agent checks the role with the backend on every approval. */
  mayApprove: boolean;
  /** The decision being sent, if any: both buttons are disabled meanwhile. */
  deciding: Decision | null;
  /** Another request (a question) is in flight. */
  disabled: boolean;
  onDecide: (decision: Decision) => void;
}

/**
 * A maintenance work order the assistant proposes (ADR-0020). Nothing is written until a human
 * approves it, and a work order never commands a robot. The summary is model text, so it is
 * rendered as plain text like every answer (React escapes it; no HTML, no markdown).
 */
export function ProposalCard({
  proposal,
  mayApprove,
  deciding,
  disabled,
  onDecide,
}: ProposalCardProps) {
  const titleId = useId();
  const badge = PRIORITY_BADGE[proposal.priority];
  const locked = disabled || deciding !== null;

  return (
    <li className="chat__turn chat__turn--assistant chat__turn--proposal">
      <div
        className="proposal"
        role="group"
        aria-labelledby={titleId}
        aria-busy={deciding !== null}
      >
        <div className="proposal__head">
          <p id={titleId} className="proposal__title">
            Maintenance proposal
          </p>
          <span className={`badge badge--${badge.tone} proposal__priority`}>{badge.label}</span>
        </div>
        <dl className="proposal__facts">
          <dt>Robot</dt>
          <dd className="proposal__robot">{proposal.robot_id}</dd>
        </dl>
        <p className="chat__text proposal__summary">{proposal.summary}</p>
        <p className="proposal__note">
          Nothing is created until it is approved. Approving creates a work order for people; it
          never moves or stops a robot.
        </p>
        {!mayApprove && (
          <p className="proposal__note">
            Only a maintenance engineer or an admin can approve it. You can reject it.
          </p>
        )}
        <div className="proposal__actions">
          {mayApprove && (
            <button
              type="button"
              className="button button--primary button--small"
              disabled={locked}
              onClick={() => {
                onDecide('approve');
              }}
            >
              Approve
            </button>
          )}
          <button
            type="button"
            className="button button--small"
            disabled={locked}
            onClick={() => {
              onDecide('reject');
            }}
          >
            Reject
          </button>
          {deciding !== null && (
            <span className="proposal__sending">
              {deciding === 'approve' ? 'Sending your approval…' : 'Sending your rejection…'}
            </span>
          )}
        </div>
      </div>
    </li>
  );
}
