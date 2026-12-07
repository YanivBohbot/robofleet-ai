import { RobotConflictError, RobotNotFoundError } from '../domain/errors';
import type { Robot, RobotRegistration } from '../domain/robot';
import { InMemoryRobotRepository } from '../../../../test/fakes/in-memory-robot.repository';
import { RobotRegistryService } from './robot-registry.service';

const NOW = new Date('2026-12-07T10:00:00.000Z');
const LATER = new Date('2026-12-07T11:00:00.000Z');

const REGISTRATION: RobotRegistration = {
  serialNumber: 'SIM-AMR-0001',
  model: 'sim-amr-v1',
  siteId: 'warehouse-1',
  capabilities: ['navigate', 'transport'],
  firmwareVersion: null,
  softwareVersion: null,
};

function setup() {
  const repository = new InMemoryRobotRepository();
  let now = NOW;
  const service = new RobotRegistryService(repository, () => now);
  return {
    repository,
    service,
    advanceClock: () => {
      now = LATER;
    },
  };
}

function robot(serial: string, overrides: Partial<Robot> = {}): Robot {
  return {
    ...REGISTRATION,
    serialNumber: serial,
    robotId: `rbt-${serial.toLowerCase()}`,
    lifecycleState: 'ACTIVE',
    registeredAt: NOW,
    ...overrides,
  };
}

describe('RobotRegistryService.register', () => {
  it('creates a new robot: derived id, ACTIVE, registered now', async () => {
    const { service, repository } = setup();

    const result = await service.register(REGISTRATION);

    expect(result).toEqual({
      created: true,
      robot: {
        ...REGISTRATION,
        robotId: 'rbt-sim-amr-0001',
        lifecycleState: 'ACTIVE',
        registeredAt: NOW,
      },
    });
    expect(repository.robots.get('rbt-sim-amr-0001')).toEqual(result.robot);
  });

  it('returns the stored robot unchanged for an identical re-registration (idempotent)', async () => {
    const { service, advanceClock } = setup();
    await service.register(REGISTRATION);
    advanceClock();

    const again = await service.register({
      ...REGISTRATION,
      capabilities: ['transport', 'navigate'],
    });

    expect(again.created).toBe(false);
    expect(again.robot.robotId).toBe('rbt-sim-amr-0001');
    // Same registered_at as the first registration, not the time of the retry.
    expect(again.robot.registeredAt).toEqual(NOW);
  });

  it('rejects a re-registration with different attributes (conflict, naming the fields)', async () => {
    const { service, repository } = setup();
    await service.register(REGISTRATION);

    const attempt = service.register({ ...REGISTRATION, model: 'sim-amr-v2' });

    await expect(attempt).rejects.toBeInstanceOf(RobotConflictError);
    await expect(attempt).rejects.toMatchObject({
      robotId: 'rbt-sim-amr-0001',
      fields: ['model'],
    });
    expect(repository.robots.get('rbt-sim-amr-0001')?.model).toBe('sim-amr-v1');
  });

  it('rejects a serial that differs only by case (same robot_id, different serial)', async () => {
    const { service } = setup();
    await service.register(REGISTRATION);

    await expect(
      service.register({ ...REGISTRATION, serialNumber: 'sim-amr-0001' }),
    ).rejects.toMatchObject({ fields: ['serial_number'] });
  });

  describe('concurrent registration (the insert loses the race)', () => {
    it('returns the winner as an idempotent result when it is identical', async () => {
      const { service, repository } = setup();
      const winner = robot('SIM-AMR-0001', { registeredAt: LATER });
      repository.beforeCreate = () => repository.robots.set(winner.robotId, winner);

      const result = await service.register(REGISTRATION);

      expect(result).toEqual({ created: false, robot: winner });
    });

    it('rejects with a conflict when the winner differs', async () => {
      const { service, repository } = setup();
      const winner = robot('SIM-AMR-0001', { siteId: 'warehouse-2' });
      repository.beforeCreate = () => repository.robots.set(winner.robotId, winner);

      await expect(service.register(REGISTRATION)).rejects.toMatchObject({
        name: 'RobotConflictError',
        fields: ['site_id'],
      });
    });
  });
});

describe('RobotRegistryService.get', () => {
  it('returns a registered robot', async () => {
    const { service } = setup();
    const { robot: registered } = await service.register(REGISTRATION);

    await expect(service.get('rbt-sim-amr-0001')).resolves.toEqual(registered);
  });

  it('rejects an unknown robot_id with RobotNotFoundError', async () => {
    const { service } = setup();

    await expect(service.get('rbt-nope')).rejects.toBeInstanceOf(RobotNotFoundError);
  });
});

describe('RobotRegistryService.list', () => {
  async function seeded() {
    const s = setup();
    for (const serial of ['B-3', 'A-1', 'C-4', 'A-2', 'D-5']) {
      await s.service.register({
        ...REGISTRATION,
        serialNumber: serial,
        siteId: serial.startsWith('A') ? 'site-a' : 'site-b',
      });
    }
    return s;
  }

  it('pages in robot_id order and gives the last id of a full page as the next position', async () => {
    const { service } = await seeded();

    const first = await service.list({ limit: 2 });
    expect(first.items.map((r) => r.robotId)).toEqual(['rbt-a-1', 'rbt-a-2']);
    expect(first.nextAfter).toBe('rbt-a-2');

    const second = await service.list({ limit: 2, afterRobotId: 'rbt-a-2' });
    expect(second.items.map((r) => r.robotId)).toEqual(['rbt-b-3', 'rbt-c-4']);

    const last = await service.list({ limit: 2, afterRobotId: 'rbt-c-4' });
    expect(last).toMatchObject({ nextAfter: null });
    expect(last.items.map((r) => r.robotId)).toEqual(['rbt-d-5']);
  });

  it('has no next position when the page is exactly the remaining robots', async () => {
    const { service } = await seeded();

    await expect(service.list({ limit: 5 })).resolves.toMatchObject({ nextAfter: null });
  });

  it('filters by site_id and model', async () => {
    const { service } = await seeded();

    const siteA = await service.list({ limit: 50, siteId: 'site-a' });
    expect(siteA.items.map((r) => r.robotId)).toEqual(['rbt-a-1', 'rbt-a-2']);
    await expect(service.list({ limit: 50, model: 'other' })).resolves.toEqual({
      items: [],
      nextAfter: null,
    });
  });
});
