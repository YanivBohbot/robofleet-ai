import { MISSION_STATES, isFinal, statesLeadingTo } from './mission';

describe('mission state machine', () => {
  it('allows exactly these transitions', () => {
    expect(
      Object.fromEntries(MISSION_STATES.map((state) => [state, statesLeadingTo(state)])),
    ).toEqual({
      ASSIGNED: [],
      IN_PROGRESS: ['ASSIGNED'],
      COMPLETED: ['ASSIGNED', 'IN_PROGRESS'],
      FAILED: ['ASSIGNED', 'IN_PROGRESS'],
      CANCELLED: ['ASSIGNED', 'IN_PROGRESS'],
    });
  });

  it('has three final states', () => {
    expect(MISSION_STATES.filter(isFinal)).toEqual(['COMPLETED', 'FAILED', 'CANCELLED']);
  });
});
