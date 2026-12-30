import { useState } from 'react';

/**
 * The robot that the camera follows, or null. It turns on when someone takes control of the selected
 * robot. Another selected robot turns it off.
 */
export function useFollowedRobot(selectedId: string | null, isDriven: boolean) {
  const [followedId, setFollowedId] = useState<string | null>(null);
  const [wasDriven, setWasDriven] = useState(isDriven);
  // Only when the driving starts: the operator can turn it off and go on driving.
  if (isDriven !== wasDriven) {
    setWasDriven(isDriven);
    if (isDriven) {
      setFollowedId(selectedId);
    }
  } else if (followedId !== null && followedId !== selectedId) {
    setFollowedId(null);
  }
  return [followedId, setFollowedId] as const;
}
