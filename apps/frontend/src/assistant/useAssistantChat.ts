/**
 * The assistant's conversation state and its two actions: ask a question (through the stream
 * route, `chatStream.ts`, with live progress) and decide on a maintenance proposal (ADR-0020).
 *
 * - The conversation lives in this state for the session only: it is never persisted.
 * - A proposal is kept apart from the turns (never sent as history) until it is decided. The
 *   server holds it too: a question asked meanwhile gets a 409 that carries it, and it comes back.
 * - One question at a time. Its AbortController is aborted when the panel unmounts (logout,
 *   another tab), so the server cancels the run; an aborted question sets no error.
 * - A failure worth retrying (503, 504, unreachable) keeps its question for "Try again", and the
 *   question goes back into the box unless the user has typed a new one.
 */
import { useEffect, useRef, useState } from 'react';

import { ApiError, isAbort, isUnauthorized } from '../api/http';
import type { ChatAnswer, NeedsApproval } from '../api/types';
import { useAuthedRequest } from '../auth/AuthContext';
import { MAX_MESSAGE_LENGTH, sendDecision, type ChatTurn, type Decision } from './chatApi';
import {
  chatErrorMessage,
  decisionErrorMessage,
  isRetryable,
  pendingProposalOf,
} from './chatErrors';
import { useStreamingChat } from './chatStream';
import { toolLabel } from './toolProgress';

export function useAssistantChat() {
  const request = useAuthedRequest();
  const streamChat = useStreamingChat();
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState('');
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null);
  /** The live progress line from the stream's tool events; null until the first one. */
  const [progress, setProgress] = useState<string | null>(null);
  const [proposal, setProposal] = useState<NeedsApproval | null>(null);
  const [deciding, setDeciding] = useState<Decision | null>(null);
  const [error, setError] = useState<string | null>(null);
  /** The question of a failure worth retrying: "Try again" sends it. */
  const [retryQuestion, setRetryQuestion] = useState<string | null>(null);
  const inFlight = useRef<AbortController | null>(null);
  const nextId = useRef(1);
  const busy = pendingQuestion !== null || deciding !== null;

  useEffect(
    () => () => {
      inFlight.current?.abort();
      inFlight.current = null;
    },
    [],
  );

  /** Adds the user's line and the answer; a decision's answer also carries its outcome line. */
  function appendExchange(userText: string, answer: ChatAnswer, isDecision: boolean) {
    const userId = nextId.current++;
    const answerId = nextId.current++;
    const reply: ChatTurn = {
      id: answerId,
      role: 'assistant',
      content: answer.answer,
      refused: answer.refused,
      toolsUsed: answer.tools_used,
      ...(isDecision ? { outcome: answer.decision_outcome ?? null } : {}),
    };
    setTurns((previous) => [...previous, { id: userId, role: 'user', content: userText }, reply]);
    // The answer, or a resumed run, may stop on a (new) proposal.
    setProposal(answer.needs_approval ?? null);
  }

  async function ask(rawQuestion: string) {
    const question = rawQuestion.trim();
    if (busy || question.length === 0 || question.length > MAX_MESSAGE_LENGTH) {
      return;
    }
    const controller = new AbortController();
    inFlight.current = controller;
    setPendingQuestion(question);
    setProgress(null);
    setError(null);
    setRetryQuestion(null);
    // Clear the box only if it holds this question: "Try again" must not erase a new draft.
    setDraft((current) => (current.trim() === question ? '' : current));
    try {
      const answer = await streamChat(question, turns, {
        signal: controller.signal,
        onProgress: (event) => {
          if (event.status === 'started') {
            setProgress(toolLabel(event.name));
          }
        },
      });
      appendExchange(question, answer, false);
    } catch (caught) {
      // Aborted: the panel is gone. Unauthorized: the login screen replaces the panel.
      if (isAbort(caught) || isUnauthorized(caught)) {
        return;
      }
      // 409: a proposal of this user is still pending on the server. Show it again.
      const stillPending = pendingProposalOf(caught);
      if (stillPending !== null) {
        setProposal(stillPending);
      }
      setError(chatErrorMessage(caught));
      setRetryQuestion(isRetryable(caught) ? question : null);
      setDraft((current) => (current.trim() === '' ? question : current));
    } finally {
      if (inFlight.current === controller) {
        inFlight.current = null;
        setPendingQuestion(null);
        setProgress(null);
      }
    }
  }

  async function decide(decision: Decision) {
    if (busy || proposal === null) {
      return;
    }
    setDeciding(decision);
    setError(null);
    setRetryQuestion(null);
    try {
      const answer = await sendDecision(request, proposal, decision);
      const verb = decision === 'approve' ? 'Approved' : 'Rejected';
      appendExchange(`${verb} the maintenance proposal for ${proposal.robot_id}.`, answer, true);
    } catch (caught) {
      if (isUnauthorized(caught)) {
        return;
      }
      if (caught instanceof ApiError && caught.status === 404) {
        // Gone on the server (decided elsewhere or expired): dead buttons would trap the user.
        setProposal(null);
      }
      setError(decisionErrorMessage(caught));
    } finally {
      setDeciding(null);
    }
  }

  /** Clears the turns only: a pending proposal stays, since the server still holds it. */
  function newConversation() {
    setTurns([]);
    setError(null);
    setRetryQuestion(null);
  }

  return {
    turns,
    draft,
    setDraft,
    pendingQuestion,
    progress,
    proposal,
    deciding,
    error,
    retryQuestion,
    busy,
    ask,
    decide,
    newConversation,
  };
}
