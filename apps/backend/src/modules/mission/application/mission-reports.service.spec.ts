import { InMemoryMissionRepository } from '../../../../test/fakes/missions';
import { MissionUnavailableError } from '../domain/errors';
import type { Mission, MissionEnd, MissionState } from '../domain/mission';
import { IN_FLIGHT_MARGIN_MS, MissionReportsService } from './mission-reports.service';

const ROBOT = 'rbt-sim-amr-0001';
const MISSION = '0193b0a0-0000-7000-8000-0000000000aa';
const OTHER_MISSION = '0193b0a0-0000-7000-8000-0000000000bb';
const NOW = new Date('2026-12-28T10:00:00.000Z');
const LONG_AGO = new Date('2026-12-28T09:00:00.000Z');

async function setup(state: MissionState, times: Partial<Mission> = {}) {
  const repository = new InMemoryMissionRepository();
  const logger = { warn: jest.fn(), error: jest.fn() };
  await repository.create({
    missionId: MISSION,
    robotId: ROBOT,
    target: { xM: 1, yM: 2 },
    state,
    failureReason: null,
    requestedBy: '11111111-1111-4111-8111-111111111111',
    createdAt: LONG_AGO,
    startedAt: state === 'ASSIGNED' ? null : LONG_AGO,
    endedAt: null,
    ...times,
  });
  const reports = new MissionReportsService(repository, logger, () => NOW);
  const row = () => repository.rows.get(MISSION);
  const report = (activeMissionId: string | null, lastMission: MissionEnd | null = null) =>
    reports.robotsReported([{ robotId: ROBOT, activeMissionId, lastMission }], NOW);
  return { reports, repository, logger, row, report };
}

describe('MissionReportsService.missionFinished', () => {
  it.each<[MissionState, MissionEnd['outcome'], MissionEnd['reason']]>([
    ['IN_PROGRESS', 'COMPLETED', null],
    ['IN_PROGRESS', 'FAILED', 'low_battery'],
    ['IN_PROGRESS', 'CANCELLED', null],
    ['ASSIGNED', 'COMPLETED', null],
    ['ASSIGNED', 'FAILED', 'emergency_stop'],
  ])('closes an %s mission: %s %s', async (state, outcome, reason) => {
    const { reports, row } = await setup(state);

    await reports.missionFinished({ missionId: MISSION, robotId: ROBOT, outcome, reason });

    expect(row()).toMatchObject({ state: outcome, failureReason: reason, endedAt: NOW });
  });

  it('ignores a repeated or contradictory report: a final state never changes', async () => {
    const { reports, row } = await setup('IN_PROGRESS');
    const end = { missionId: MISSION, robotId: ROBOT, reason: null };
    await reports.missionFinished({ ...end, outcome: 'COMPLETED' });
    const closed = { ...row() };

    await reports.missionFinished({ ...end, outcome: 'COMPLETED' });
    await reports.missionFinished({ ...end, outcome: 'FAILED', reason: 'low_battery' });

    expect(row()).toEqual(closed);
  });

  it('keeps no failure reason on a mission that did not fail', async () => {
    const { reports, row } = await setup('IN_PROGRESS');

    await reports.missionFinished({
      missionId: MISSION,
      robotId: ROBOT,
      outcome: 'COMPLETED',
      reason: 'low_battery',
    });

    expect(row()).toMatchObject({ state: 'COMPLETED', failureReason: null });
  });

  it.each([
    ['an unknown mission', OTHER_MISSION, ROBOT],
    ["another robot's mission", MISSION, 'rbt-sim-amr-0002'],
  ])('ignores %s with a warning', async (_case, missionId, robotId) => {
    const { reports, row, logger } = await setup('IN_PROGRESS');

    await reports.missionFinished({ missionId, robotId, outcome: 'COMPLETED', reason: null });

    expect(row()).toMatchObject({ state: 'IN_PROGRESS' });
    expect(logger.warn).toHaveBeenCalledTimes(1);
  });

  it('fails when the database is down, so that the channel tries again', async () => {
    const { reports, repository } = await setup('IN_PROGRESS');
    repository.isDown = true;

    await expect(
      reports.missionFinished({
        missionId: MISSION,
        robotId: ROBOT,
        outcome: 'COMPLETED',
        reason: null,
      }),
    ).rejects.toBeInstanceOf(MissionUnavailableError);
  });
});

describe('MissionReportsService.robotsReported', () => {
  it('starts an ASSIGNED mission that the robot is running (lost confirmation)', async () => {
    const { row, report } = await setup('ASSIGNED');

    await report(MISSION);

    expect(row()).toMatchObject({ state: 'IN_PROGRESS', startedAt: NOW });
  });

  it('changes nothing when the robot still runs its IN_PROGRESS mission', async () => {
    const { row, report } = await setup('IN_PROGRESS');

    await report(MISSION);

    expect(row()).toMatchObject({ state: 'IN_PROGRESS', startedAt: LONG_AGO });
  });

  it.each<MissionState>(['ASSIGNED', 'IN_PROGRESS'])(
    'closes an %s mission that ended during the cut, with its real outcome',
    async (state) => {
      const { row, report } = await setup(state);

      await report(null, { missionId: MISSION, outcome: 'FAILED', reason: 'low_battery' });

      expect(row()).toMatchObject({
        state: 'FAILED',
        failureReason: 'low_battery',
        endedAt: NOW,
      });
    },
  );

  it.each<[string, string | null, MissionEnd | null]>([
    ['no mission (a restarted simulator)', null, null],
    ['only another mission', OTHER_MISSION, null],
    [
      'only the end of another mission',
      null,
      { missionId: OTHER_MISSION, outcome: 'COMPLETED', reason: null },
    ],
  ])('fails a mission when the robot knows %s', async (_case, active, last) => {
    const { row, report } = await setup('IN_PROGRESS');

    await report(active, last);

    expect(row()).toMatchObject({ state: 'FAILED', failureReason: 'lost_by_robot' });
  });

  it.each<[string, MissionState, Partial<Mission>]>([
    ['created', 'ASSIGNED', { createdAt: new Date(NOW.getTime() - IN_FLIGHT_MARGIN_MS + 1) }],
    ['accepted', 'IN_PROGRESS', { startedAt: NOW }],
    ['created after the hello', 'ASSIGNED', { createdAt: new Date(NOW.getTime() + 60_000) }],
  ])(
    'spares a mission that was just %s: its command may be in flight',
    async (_c, state, times) => {
      const { row, report } = await setup(state, times);

      await report(null);

      expect(row()).toMatchObject({ state });
    },
  );

  it('fails a mission just older than the margin', async () => {
    const { row, report } = await setup('ASSIGNED', {
      createdAt: new Date(NOW.getTime() - IN_FLIGHT_MARGIN_MS),
    });

    await report(null);

    expect(row()).toMatchObject({ state: 'FAILED' });
  });

  it('fails a mission accepted just before the robot restarted: no margin once confirmed', async () => {
    const { row, report } = await setup('IN_PROGRESS', { startedAt: new Date(NOW.getTime() - 1) });

    await report(null);

    expect(row()).toMatchObject({ state: 'FAILED', failureReason: 'lost_by_robot' });
  });

  it('is safe to repeat, and repairs each robot on its own', async () => {
    const { reports, repository, row } = await setup('IN_PROGRESS');
    await repository.create({
      ...(row() as Mission),
      missionId: OTHER_MISSION,
      robotId: 'rbt-sim-amr-0002',
    });
    const both = [
      { robotId: ROBOT, activeMissionId: null, lastMission: null },
      { robotId: 'rbt-sim-amr-0002', activeMissionId: OTHER_MISSION, lastMission: null },
      { robotId: 'rbt-sim-amr-0003', activeMissionId: null, lastMission: null },
    ];

    await reports.robotsReported(both, NOW);
    await reports.robotsReported(both, NOW);

    expect(row()).toMatchObject({ state: 'FAILED', failureReason: 'lost_by_robot' });
    expect(repository.rows.get(OTHER_MISSION)).toMatchObject({ state: 'IN_PROGRESS' });
  });

  it('warns about a robot that runs a mission the backend does not have as active', async () => {
    const { report, logger, row } = await setup('CANCELLED');

    await report(MISSION);

    expect(row()).toMatchObject({ state: 'CANCELLED' });
    expect(logger.warn).toHaveBeenCalledTimes(1);
  });
});
