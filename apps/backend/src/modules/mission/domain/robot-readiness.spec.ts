import { whyNotReady, type LiveRobot, type RegisteredRobot } from './robot-readiness';

const ROBOT: RegisteredRobot = { isActive: true, canNavigate: true };
const LIVE: LiveRobot = {
  connectivity: 'ONLINE',
  operationalStatus: 'IDLE',
  charging: false,
  batteryPercentage: 25,
};

describe('whyNotReady', () => {
  it('accepts a robot that is online with a battery of exactly 25 %', () => {
    expect(whyNotReady(ROBOT, LIVE)).toBeNull();
    // A robot that has not sent its status yet: the robot itself decides.
    expect(whyNotReady(ROBOT, { ...LIVE, operationalStatus: null, charging: null })).toBeNull();
  });

  it.each<[string, Partial<RegisteredRobot>, Partial<LiveRobot>]>([
    ['not in service', { isActive: false }, {}],
    ['cannot navigate', { canNavigate: false }, {}],
    ['not online', {}, { connectivity: 'STALE' }],
    ['not online', {}, { connectivity: 'UNKNOWN' }],
    ['emergency stopped', {}, { operationalStatus: 'EMERGENCY_STOPPED' }],
    ['charging', {}, { operationalStatus: 'CHARGING' }],
    ['charging', {}, { charging: true }],
    ['battery is too low', {}, { batteryPercentage: 24.9 }],
    ['battery level is unknown', {}, { batteryPercentage: null }],
  ])('refuses: %s', (reason, robot, live) => {
    expect(whyNotReady({ ...ROBOT, ...robot }, { ...LIVE, ...live })).toContain(reason);
  });
});
