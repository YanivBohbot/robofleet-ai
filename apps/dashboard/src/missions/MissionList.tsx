import type { Mission } from '../api/missions';
import { formatWallTime, shortRobotId } from '../fleet/format';
import { MISSION_STATE_TEXT, failureText } from './missionText';
import { formatTarget } from './targetPoint';

const SHOWN = 8;

interface MissionListProps {
  /** Newest first. Undefined until the first answer. */
  missions: readonly Mission[] | undefined;
  isError: boolean;
}

/** The last missions of the whole fleet. Read-only, for every role. */
export function MissionList({ missions, isError }: MissionListProps) {
  return (
    <section className="panel" aria-labelledby="mission-list-title">
      <div className="panel__head">
        <h2 id="mission-list-title" className="panel__title">
          Last missions
        </h2>
        <p className="table-note">Your local time</p>
      </div>
      {isError && (
        <p className="notice">
          The missions cannot be loaded.{missions !== undefined && ' This list may be out of date.'}
        </p>
      )}
      {missions === undefined && !isError && <p className="empty">Loading the missions…</p>}
      {missions?.length === 0 && <p className="empty">No missions yet.</p>}
      {missions !== undefined && missions.length > 0 && (
        <ul className="mission-list" aria-label="Last missions">
          {missions.slice(0, SHOWN).map((mission) => (
            <MissionRow key={mission.mission_id} mission={mission} />
          ))}
        </ul>
      )}
    </section>
  );
}

function MissionRow({ mission }: { mission: Mission }) {
  const state = MISSION_STATE_TEXT[mission.state];
  return (
    <li className="mission-list__row">
      <span className="mission-list__what" title={mission.robot_id}>
        {shortRobotId(mission.robot_id)} to {formatTarget(mission.target)}
      </span>
      <span className={`status status--${state.tone}`}>{state.label}</span>
      <span className="mission-list__more">
        <time dateTime={mission.created_at} className="num">
          {formatWallTime(mission.created_at)}
        </time>
        {mission.state === 'FAILED' && <> {failureText(mission.failure_reason)}</>}
      </span>
    </li>
  );
}
