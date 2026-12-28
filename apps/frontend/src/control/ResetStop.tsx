import { useRef, useState } from 'react';

import { robotName } from '../fleet/format';

interface ResetStopProps {
  robotId: string;
  isSending: boolean;
  onReset: () => void;
}

/**
 * The reset asks first, because the robot moves again by itself afterwards. The question is in the
 * page and not in a modal dialog, which would make the emergency stop button unusable.
 */
export function ResetStop({ robotId, isSending, onReset }: ResetStopProps) {
  const [isAsking, setIsAsking] = useState(false);
  const askButton = useRef<HTMLButtonElement>(null);
  const name = robotName(robotId);
  return (
    <>
      <button
        ref={askButton}
        type="button"
        className="button"
        aria-expanded={isAsking}
        disabled={isSending}
        onClick={() => {
          setIsAsking(!isAsking);
        }}
      >
        Reset the emergency stop
      </button>
      {isAsking && (
        <div className="reset-question" role="group" aria-label="Confirm the reset">
          <p>
            Reset {name}? It goes back to its patrol and <strong>moves again at once</strong>.
          </p>
          <div className="button-row">
            <button
              type="button"
              className="button button--small"
              onClick={() => {
                setIsAsking(false);
                onReset();
              }}
            >
              Yes, reset {name}
            </button>
            <button
              type="button"
              className="button button--small"
              onClick={() => {
                setIsAsking(false);
                // The button that had the focus is gone.
                askButton.current?.focus();
              }}
            >
              Keep it stopped
            </button>
          </div>
        </div>
      )}
    </>
  );
}
