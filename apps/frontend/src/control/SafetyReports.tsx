import { robotName } from '../fleet/format';
import { safetyHeadline } from './safetyOutcome';
import type { SafetyReport } from './useSafetyCommands';

/*
 * What the API really answered to each stop or reset. This is not the robot's state: that one comes
 * only from the live data.
 */

const CLOCK = new Intl.DateTimeFormat('en-GB', {
  hour: '2-digit',
  minute: '2-digit',
  second: '2-digit',
});

interface SafetyReportsProps {
  reports: readonly SafetyReport[];
}

/** The stops and resets that are on their way or confirmed. */
export function SafetyNotes({ reports }: SafetyReportsProps) {
  return (
    // Always in the page, so that screen readers announce the first message too.
    <div role="status" className="safety-notes">
      {reports.map((report) => {
        const name = robotName(report.robotId);
        if (report.kind === 'sending') {
          return (
            <p key={report.robotId} className="safety-note">
              {name}: sending the {report.command}, not confirmed yet.
            </p>
          );
        }
        if (report.kind === 'confirmed') {
          return (
            <p key={report.robotId} className="safety-note safety-note--ok">
              {name} confirmed the {report.command} at {CLOCK.format(report.at)}.
            </p>
          );
        }
        return null;
      })}
    </div>
  );
}

interface SafetyAlertsProps extends SafetyReportsProps {
  onDismiss: (robotId: string) => void;
}

/** The stops and resets that failed or are in doubt, whichever robot is selected. */
export function SafetyAlerts({ reports, onDismiss }: SafetyAlertsProps) {
  return (
    <>
      {reports.map((report) => {
        const { robotId, command, kind, detail, at } = report;
        if (kind === 'sending' || kind === 'confirmed') {
          return null;
        }
        return (
          // A new press is a new alert: the key makes screen readers announce it again.
          <div key={report.press} className="safety-alert" role="alert">
            <p>
              {robotName(robotId)}, {command === 'stop' ? 'emergency stop' : 'reset'} at{' '}
              {CLOCK.format(at)}
            </p>
            <p className="safety-alert__headline">{safetyHeadline(command, kind)}</p>
            {detail !== null && <p>{detail}</p>}
            <button
              type="button"
              className="button button--small"
              onClick={() => {
                onDismiss(robotId);
              }}
            >
              Dismiss
            </button>
          </div>
        );
      })}
    </>
  );
}
