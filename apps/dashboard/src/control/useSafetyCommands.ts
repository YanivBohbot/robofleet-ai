import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useRef, useState } from 'react';

import { robotPath } from '../api/robots';
import { useAuthedRequest } from '../auth/AuthContext';
import { LIVE_SNAPSHOT_KEY } from '../fleet/useLiveSnapshot';
import { MISSIONS_KEY } from '../missions/useMissions';
import {
  checkConfirmation,
  outcomeOfError,
  type SafetyCommand,
  type SafetyOutcome,
} from './safetyOutcome';

/**
 * Past this delay the page stops waiting and says "not confirmed". The backend answers a stop
 * within about 2 s. A reset takes longer, because it is stored before and after it is sent.
 */
export const SAFETY_TIMEOUT_MS: Record<SafetyCommand, number> = { stop: 5_000, reset: 10_000 };

/** The last safety command sent to one robot, and what is known about it. */
export interface SafetyReport extends SafetyOutcome {
  robotId: string;
  command: SafetyCommand;
  /** Numbers the button presses: only the answer to the latest press of a robot counts. */
  press: number;
  /** When this outcome was known, in browser time. */
  at: Date;
}

export interface SafetyCommands {
  /** At most one per robot, newest press first. */
  reports: readonly SafetyReport[];
  send: (robotId: string, command: SafetyCommand) => void;
  dismiss: (robotId: string) => void;
}

/**
 * Emergency stop and reset. It lives in the app shell, so that an unconfirmed stop stays on screen
 * when the operator selects another robot or opens another tab.
 *
 * Every press sends a request at once, even while an earlier one still waits for its answer.
 */
export function useSafetyCommands(): SafetyCommands {
  const request = useAuthedRequest();
  const queryClient = useQueryClient();
  const presses = useRef(0);
  const [reports, setReports] = useState<readonly SafetyReport[]>([]);

  const { mutate } = useMutation({
    // The default pauses a request while the browser is offline and sends it later. A stop must
    // fail now, and a late reset would move the robot by surprise.
    networkMode: 'always',
    mutationFn: async ({ robotId, command }: SafetyReport) => {
      const path = robotPath(
        robotId,
        command === 'stop' ? '/emergency-stop' : '/emergency-stop/reset',
      );
      const body = await request(path, {
        method: 'POST',
        signal: AbortSignal.timeout(SAFETY_TIMEOUT_MS[command]),
      });
      checkConfirmation(body, robotId);
    },
    onSuccess: (_data, report) => {
      recordOutcome(report, { kind: 'confirmed', detail: null });
    },
    onError: (error, report) => {
      recordOutcome(report, outcomeOfError(error));
    },
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: LIVE_SNAPSHOT_KEY });
      void queryClient.invalidateQueries({ queryKey: MISSIONS_KEY });
    },
  });

  function recordOutcome(sent: SafetyReport, outcome: SafetyOutcome) {
    setReports((current) =>
      current.map((report) =>
        report.press === sent.press ? { ...report, ...outcome, at: new Date() } : report,
      ),
    );
  }

  function dismiss(robotId: string) {
    setReports((current) => current.filter((report) => report.robotId !== robotId));
  }

  function send(robotId: string, command: SafetyCommand) {
    presses.current += 1;
    const report: SafetyReport = {
      robotId,
      command,
      press: presses.current,
      kind: 'sending',
      detail: null,
      at: new Date(),
    };
    setReports((current) => [report, ...current.filter((other) => other.robotId !== robotId)]);
    mutate(report);
  }

  return { reports, send, dismiss };
}
