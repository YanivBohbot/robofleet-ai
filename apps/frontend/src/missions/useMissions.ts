import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';

import {
  cancelMissionPath,
  isActiveMission,
  parseMission,
  parseMissionList,
  type Mission,
  type MissionTarget,
} from '../api/missions';
import { useAuthedRequest } from '../auth/AuthContext';

export const MISSIONS_KEY = ['missions'] as const;

const POLL_WHILE_ACTIVE_MS = 1000;
/** Another operator can start a mission, so the list is never left alone. */
const POLL_WHILE_IDLE_MS = 5000;

/**
 * The backend waits up to 2 s for the robot, and reads and writes its database before and after.
 * Past this delay the page stops waiting: the result is unknown, not failed.
 */
const REQUEST_TIMEOUT_MS = 10_000;

/** The newest missions of the fleet, refreshed faster while one of them is active. */
export function useMissions() {
  const request = useAuthedRequest();
  return useQuery({
    queryKey: MISSIONS_KEY,
    queryFn: async ({ signal }) =>
      parseMissionList(await request('/api/v1/missions?limit=20', { signal })),
    refetchInterval: (query) =>
      query.state.data?.some(isActiveMission) === true ? POLL_WHILE_ACTIVE_MS : POLL_WHILE_IDLE_MS,
  });
}

/** Puts the backend's answer in the list at once, so the page does not wait for the refetch. */
function useStoreMission() {
  const queryClient = useQueryClient();
  return (mission: Mission) => {
    queryClient.setQueryData<Mission[]>(MISSIONS_KEY, (missions = []) =>
      missions.some((known) => known.mission_id === mission.mission_id)
        ? missions.map((known) => (known.mission_id === mission.mission_id ? mission : known))
        : [mission, ...missions],
    );
  };
}

export interface SendMissionRequest {
  robotId: string;
  target: MissionTarget;
}

export function useSendMission() {
  const request = useAuthedRequest();
  const queryClient = useQueryClient();
  const storeMission = useStoreMission();
  return useMutation({
    // Never hold a command back while the browser is offline: it would leave later, by surprise.
    networkMode: 'always',
    mutationFn: async ({ robotId, target }: SendMissionRequest) =>
      parseMission(
        await request('/api/v1/missions', {
          method: 'POST',
          body: { robot_id: robotId, target },
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        }),
      ),
    onSuccess: storeMission,
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: MISSIONS_KEY });
    },
  });
}

export function useCancelMission() {
  const request = useAuthedRequest();
  const queryClient = useQueryClient();
  const storeMission = useStoreMission();
  return useMutation({
    networkMode: 'always',
    mutationFn: async (mission: Mission) =>
      parseMission(
        await request(cancelMissionPath(mission.mission_id), {
          method: 'POST',
          signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS),
        }),
      ),
    onSuccess: storeMission,
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: MISSIONS_KEY });
    },
  });
}
