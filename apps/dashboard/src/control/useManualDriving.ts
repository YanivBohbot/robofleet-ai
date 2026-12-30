import { useCallback, useEffect, useRef, useState } from 'react';

import {
  checkReleased,
  drivingSessionPath,
  parseDrivingState,
  parseTakenSession,
  takeControlPath,
  type Motion,
} from '../api/manualControl';
import { useAuthedRequestWithStatus } from '../auth/AuthContext';
import { robotName } from '../fleet/format';
import { startDriveLoop, type DriveLoop } from './driveLoop';
import { createDrivingReportStore, type DrivingReportStore } from './drivingReport';
import {
  emergencyStopText,
  notReleasedText,
  notTakenText,
  releasedText,
  sessionOverText,
  stoppedBeforeControlText,
  unconfirmedText,
  type EndText,
} from './drivingText';

/**
 * The backend waits up to 2 s for the robot, and stores the command before and after. Past this
 * delay the page stops waiting: the result is unknown, not failed.
 */
const REQUEST_TIMEOUT_MS = 10_000;

export type Driving =
  | { kind: 'not_driving' }
  | { kind: 'taking' }
  | { kind: 'driving'; sessionId: string }
  | { kind: 'releasing' }
  /** `sessionToRelease` is set after a failed release, which can be tried again. */
  | { kind: 'ended'; text: EndText; sessionToRelease: string | null };

const NOT_DRIVING: Driving = { kind: 'not_driving' };

function ended(text: EndText, sessionToRelease: string | null = null): Driving {
  return { kind: 'ended', text, sessionToRelease };
}

/** From "Take control" to the end. A ref holds the only current one: two clicks cannot start two. */
interface Session {
  robotId: string;
  takeRequest: AbortController;
  loop: DriveLoop | null;
  isReleasing: boolean;
}

export interface ManualDriving {
  driving: Driving;
  /** The last report of the driven robot. It means nothing outside the kind `driving`. */
  report: DrivingReportStore;
  take: () => void;
  release: (sessionId: string) => void;
  /** Acts at once, without waiting for a render. Never changes: the drive controls rely on it. */
  setMotion: (motion: Motion) => void;
  /** Call it before the stop is sent. Another robot's stop changes nothing. */
  endForEmergencyStop: (stoppedRobotId: string) => void;
}

/**
 * Drives the selected robot by hand (ADR-0027). Another robot or another tab ends the driving in
 * this page without releasing the robot: it stops by itself, and does not leave on patrol just
 * because someone changed tab.
 */
export function useManualDriving(robotId: string | null): ManualDriving {
  const request = useAuthedRequestWithStatus();
  const current = useRef<Session | null>(null);
  const [report] = useState(createDrivingReportStore);
  const [state, setState] = useState<{ robotId: string | null; driving: Driving }>({
    robotId,
    driving: NOT_DRIVING,
  });

  /** Nothing of the session acts any more, a late answer included. */
  const endSession = useCallback(() => {
    const session = current.current;
    current.current = null;
    session?.takeRequest.abort();
    session?.loop?.stop();
  }, []);

  useEffect(
    () => () => {
      endSession();
      setState({ robotId, driving: NOT_DRIVING });
    },
    [robotId, endSession],
  );

  const setMotion = useCallback((motion: Motion) => {
    current.current?.loop?.setMotion(motion);
  }, []);

  function startSession(sessionRobotId: string): Session {
    endSession();
    const session: Session = {
      robotId: sessionRobotId,
      takeRequest: new AbortController(),
      loop: null,
      isReleasing: false,
    };
    current.current = session;
    return session;
  }

  /** False for an answer that arrives after the operator left, stopped the robot, or tried again. */
  function isCurrent(session: Session): boolean {
    return current.current === session;
  }

  function startLoop(sessionRobotId: string, sessionId: string): DriveLoop {
    const path = drivingSessionPath(sessionRobotId, sessionId, 'drive');
    const show = (driving: Driving) => {
      setState({ robotId: sessionRobotId, driving });
    };
    report.set({ status: 'waiting', pose: null, velocity: null });
    show({ kind: 'driving', sessionId });
    return startDriveLoop({
      sendOrder: async (order, signal) =>
        parseDrivingState((await request(path, { method: 'POST', body: order, signal })).body),
      onReport: ({ pose, velocity }, status) => {
        // An old report must not hide the polled position.
        report.set(
          status === 'no_report'
            ? { status, pose: null, velocity: null }
            : { status, pose, velocity },
        );
      },
      onUnconfirmed: () => {
        report.set({ status: 'unconfirmed', pose: null, velocity: null });
      },
      onEnd: (error) => {
        current.current = null;
        show(ended(sessionOverText(robotName(sessionRobotId), error)));
      },
      onGiveUp: (detail) => {
        current.current = null;
        show(ended(unconfirmedText(robotName(sessionRobotId), detail)));
      },
    });
  }

  async function take() {
    if (robotId === null || current.current !== null) {
      return;
    }
    const session = startSession(robotId);
    setState({ robotId, driving: { kind: 'taking' } });
    try {
      const answer = await request(takeControlPath(robotId), {
        method: 'POST',
        signal: AbortSignal.any([
          session.takeRequest.signal,
          AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        ]),
      });
      const sessionId = parseTakenSession(answer, robotId);
      if (isCurrent(session)) {
        session.loop = startLoop(robotId, sessionId);
      }
    } catch (error) {
      if (isCurrent(session)) {
        current.current = null;
        setState({ robotId, driving: ended(notTakenText(robotName(robotId), error)) });
      }
    }
  }

  async function release(sessionId: string) {
    if (robotId === null || current.current?.isReleasing === true) {
      return;
    }
    // First stop the orders: none may follow the release, whatever happens to it.
    const session = startSession(robotId);
    session.isReleasing = true;
    setState({ robotId, driving: { kind: 'releasing' } });
    let result: Driving;
    try {
      const answer = await request(drivingSessionPath(robotId, sessionId, 'release'), {
        method: 'POST',
        signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
      });
      checkReleased(answer, robotId, sessionId);
      result = ended(releasedText(robotName(robotId)));
    } catch (error) {
      result = ended(notReleasedText(robotName(robotId), error), sessionId);
    }
    if (isCurrent(session)) {
      current.current = null;
      setState({ robotId, driving: result });
    }
  }

  function endForEmergencyStop(stoppedRobotId: string) {
    const session = current.current;
    if (session?.robotId !== stoppedRobotId) {
      return;
    }
    const hadControl = session.loop !== null || session.isReleasing;
    endSession();
    const text = hadControl ? emergencyStopText : stoppedBeforeControlText;
    setState({ robotId: stoppedRobotId, driving: ended(text(robotName(stoppedRobotId))) });
  }

  return {
    // Never the state of the robot that was selected before.
    driving: state.robotId === robotId ? state.driving : NOT_DRIVING,
    report,
    take: () => void take(),
    release: (sessionId) => void release(sessionId),
    setMotion,
    endForEmergencyStop,
  };
}
