import { useEffect, useId, type SyntheticEvent } from 'react';

import type { MissionTarget } from '../api/missions';
import { WAREHOUSE } from '../fleet/mapGeometry';
import { shortRobotId } from '../fleet/format';
import {
  POINT_NAMES,
  draftOf,
  formatPoint,
  hasEmptyField,
  namedTarget,
  readDraft,
  type TargetDraft,
} from './targetPoint';

interface TargetChooserProps {
  robotId: string;
  draft: TargetDraft;
  onChange: (draft: TargetDraft) => void;
  isSending: boolean;
  onSend: (target: MissionTarget) => void;
  onLeave: () => void;
}

/**
 * Choose where the robot goes. A click on the map fills in the same two fields, so the mouse and
 * the keyboard lead to the same Send button, and nothing is sent before it is pressed.
 */
export function TargetChooser({
  robotId,
  draft,
  onChange,
  isSending,
  onSend,
  onLeave,
}: TargetChooserProps) {
  const errorId = useId();
  const target = readDraft(draft);
  const isOutside = target === null && !hasEmptyField(draft);
  const robot = shortRobotId(robotId);

  // On the whole page, because a click on the map leaves the focus outside this form.
  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape' && !isSending) {
        onLeave();
      }
    }
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [onLeave, isSending]);

  function onSubmit(event: SyntheticEvent) {
    event.preventDefault();
    if (target !== null && !isSending) {
      onSend(target);
    }
  }

  return (
    <form
      className="target-chooser"
      aria-label={`Choose a point for ${robot}`}
      noValidate
      onSubmit={onSubmit}
    >
      <p>Click the floor map, pick a point, or type x and y.</p>
      <div className="button-row" role="group" aria-label="Named points">
        {POINT_NAMES.map((name) => {
          const point = namedTarget(name);
          return (
            <button
              key={name}
              type="button"
              className="point-button"
              aria-label={`Point ${name} ${formatPoint(point)}`}
              aria-pressed={target?.x_m === point.x_m && target.y_m === point.y_m}
              onClick={() => {
                onChange(draftOf(point));
              }}
            >
              {name}
            </button>
          );
        })}
      </div>
      <div className="target-chooser__fields">
        <NumberField
          label="x east (m)"
          max={WAREHOUSE.widthM}
          value={draft.x}
          errorId={isOutside ? errorId : undefined}
          onChange={(x) => {
            onChange({ ...draft, x });
          }}
        />
        <NumberField
          label="y north (m)"
          max={WAREHOUSE.heightM}
          value={draft.y}
          errorId={isOutside ? errorId : undefined}
          onChange={(y) => {
            onChange({ ...draft, y });
          }}
        />
      </div>
      {isOutside && (
        <p id={errorId} className="field__error">
          Outside the floor: x goes from 0 to {WAREHOUSE.widthM}, y from 0 to {WAREHOUSE.heightM}.
        </p>
      )}
      <div className="button-row">
        <button
          type="submit"
          className="button button--primary"
          disabled={target === null || isSending}
        >
          {isSending
            ? 'Sending…'
            : target === null
              ? `Send ${robot}`
              : `Send ${robot} to ${formatPoint(target)}`}
        </button>
        {/* Closing the form would not stop a mission that is already leaving. */}
        <button type="button" className="button" disabled={isSending} onClick={onLeave}>
          Cancel
        </button>
      </div>
    </form>
  );
}

interface NumberFieldProps {
  label: string;
  max: number;
  value: string;
  errorId: string | undefined;
  onChange: (value: string) => void;
}

function NumberField({ label, max, value, errorId, onChange }: NumberFieldProps) {
  return (
    <label className="field">
      <span className="field__label">{label}</span>
      <input
        className="field__input num"
        type="number"
        min={0}
        max={max}
        step="any"
        value={value}
        aria-invalid={errorId === undefined ? undefined : true}
        aria-describedby={errorId}
        onChange={(event) => {
          onChange(event.target.value);
        }}
      />
    </label>
  );
}
