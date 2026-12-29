import { useEffect, useRef } from 'react';

import type { Velocity } from '../api/manualControl';
import { robotName } from '../fleet/format';
import { DriveControls } from './DriveControls';
import { ROBOT_STATUS_TEXT } from './drivingText';
import { useDrivingReport, type DrivingReport, type DrivingReportStore } from './drivingReport';
import type { Driving, ManualDriving } from './useManualDriving';

interface DrivePanelProps {
  robotId: string;
  manualDriving: ManualDriving;
}

/** Take control of the selected robot, drive it by hand, release it (ADR-0027). */
export function DrivePanel({ robotId, manualDriving }: DrivePanelProps) {
  const { driving, report, take, release, setMotion } = manualDriving;
  const title = useRef<HTMLHeadingElement>(null);
  const robot = robotName(robotId);
  const { kind } = driving;
  const isWaiting = kind === 'taking' || kind === 'releasing';

  // The button that had the focus can be gone. Never take the focus from another control.
  useEffect(() => {
    if (kind === 'ended' && document.activeElement === document.body) {
      title.current?.focus({ preventScroll: true });
    }
  }, [kind]);

  return (
    <section className="panel drive-panel" aria-labelledby="drive-panel-title">
      <h2 ref={title} id="drive-panel-title" className="panel__title" tabIndex={-1}>
        Drive {robot}
      </h2>
      <div className="drive-panel__state">
        {/* Always in the page, so that screen readers announce the changes, and only those. */}
        <div role="status" aria-atomic="false" className="drive-status">
          <DrivingStatus robot={robot} driving={driving} report={report} />
        </div>
        {kind === 'driving' && <Speed report={report} />}
      </div>
      {kind === 'driving' ? (
        <DriveControls
          robot={robot}
          onMotion={setMotion}
          onRelease={() => {
            release(driving.sessionId);
          }}
        />
      ) : (
        <>
          {kind === 'not_driving' && (
            <p>Once you have control, {robot} stands still until you drive it.</p>
          )}
          <div className="button-row">
            {kind === 'ended' && driving.sessionToRelease !== null && (
              <ReleaseAgain sessionId={driving.sessionToRelease} release={release} />
            )}
            <button
              type="button"
              className="button button--primary"
              disabled={isWaiting}
              onClick={take}
            >
              Take control
            </button>
          </div>
        </>
      )}
    </section>
  );
}

interface DrivingStatusProps {
  robot: string;
  driving: Driving;
  report: DrivingReportStore;
}

function DrivingStatus({ robot, driving, report }: DrivingStatusProps) {
  switch (driving.kind) {
    case 'not_driving':
      return null;
    case 'taking':
      return <p>Waiting for {robot} to confirm. You do not have control yet.</p>;
    case 'releasing':
      return <p>Waiting for {robot} to confirm the release. You no longer drive it.</p>;
    case 'driving':
      return <ReportedStatus robot={robot} report={report} />;
    case 'ended':
      return (
        <>
          <p className="drive-status__headline">{driving.text.headline}</p>
          {driving.text.lines.map((line) => (
            <p key={line}>{line}</p>
          ))}
        </>
      );
  }
}

function ReportedStatus({ robot, report }: { robot: string; report: DrivingReportStore }) {
  const status = useDrivingReport(report, (latest) => latest.status) ?? 'waiting';
  const hasReport = status !== 'unconfirmed' && status !== 'no_report';
  return (
    <>
      <p className="drive-status__headline">{ROBOT_STATUS_TEXT[status]}</p>
      <p>
        {hasReport ? `You have control of ${robot}` : `Without orders, ${robot} stops by itself.`}
      </p>
    </>
  );
}

/** The robot's own report. Outside the live region: it can change 10 times per second. */
function Speed({ report }: { report: DrivingReportStore }) {
  const speed = useDrivingReport(report, (latest) => formatSpeed(latest, 'linear_x_mps'));
  const turning = useDrivingReport(report, (latest) => formatSpeed(latest, 'angular_z_radps'));
  if (speed === null || turning === null) {
    return null;
  }
  return (
    <dl className="drive-speed num">
      <div>
        <dt>Speed</dt>
        <dd>{speed} m/s</dd>
      </div>
      <div>
        <dt>Turning</dt>
        <dd>{turning} rad/s</dd>
      </div>
    </dl>
  );
}

function formatSpeed({ status, velocity }: DrivingReport, axis: keyof Velocity): string | null {
  const isKnown = status === 'driving' || status === 'still';
  return isKnown && velocity !== null ? velocity[axis].toFixed(2) : null;
}

function ReleaseAgain({
  sessionId,
  release,
}: {
  sessionId: string;
  release: (sessionId: string) => void;
}) {
  return (
    <button
      type="button"
      className="button"
      onClick={() => {
        release(sessionId);
      }}
    >
      Try the release again
    </button>
  );
}
