import type { RobotLiveState } from '../api/types';
import { shortRobotId, statusLabel, statusTone } from '../fleet/format';

interface RobotPickerProps {
  robots: readonly RobotLiveState[];
  selectedId: string | null;
  onSelect: (robotId: string) => void;
}

/** One button per robot, next to the controls: no need to aim at a moving robot on the map. */
export function RobotPicker({ robots, selectedId, onSelect }: RobotPickerProps) {
  const ordered = [...robots].sort((a, b) => a.robot_id.localeCompare(b.robot_id));
  return (
    <div className="robot-picker" role="group" aria-label="Choose a robot">
      {ordered.map((robot) => (
        <button
          key={robot.robot_id}
          type="button"
          className={`robot-picker__button status--${statusTone(robot.operational_status)}`}
          // Starts with the visible text (WCAG 2.5.3, label in name).
          aria-label={`${shortRobotId(robot.robot_id)}, ${robot.robot_id}`}
          aria-pressed={robot.robot_id === selectedId}
          title={statusLabel(robot.operational_status)}
          onClick={() => {
            onSelect(robot.robot_id);
          }}
        >
          {shortRobotId(robot.robot_id)}
        </button>
      ))}
    </div>
  );
}
