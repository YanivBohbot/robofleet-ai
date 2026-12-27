import { InMemoryRobotRepository } from '../../test/fakes/in-memory-robot.repository';
import { RobotRegistryService } from '../modules/fleet/application/robot-registry.service';
import type { Robot } from '../modules/fleet/domain/robot';
import { FLEET_PAGE_SIZE, FleetRegisteredRobots } from './fleet-registered-robots';

function robot(index: number, siteId: string): Robot {
  const serial = `SIM-${String(index).padStart(4, '0')}`;
  return {
    robotId: `rbt-${serial.toLowerCase()}`,
    serialNumber: serial,
    model: 'sim-amr-v1',
    siteId,
    capabilities: [],
    firmwareVersion: null,
    softwareVersion: null,
    lifecycleState: 'ACTIVE',
    registeredAt: new Date('2026-12-07T10:00:00.000Z'),
  };
}

function setup(robots: Robot[]) {
  const repository = new InMemoryRobotRepository();
  for (const r of robots) {
    repository.robots.set(r.robotId, r);
  }
  const listSpy = jest.spyOn(repository, 'list');
  const registry = new RobotRegistryService(repository, () => new Date());
  return { listSpy, adapter: new FleetRegisteredRobots(registry) };
}

describe('FleetRegisteredRobots (fleet registry -> live-state RegisteredRobots port)', () => {
  it('walks every keyset page of the registry, in robot_id order', async () => {
    const count = FLEET_PAGE_SIZE * 2 + 3;
    const { adapter, listSpy } = setup(Array.from({ length: count }, (_, i) => robot(i, 'w1')));

    const ids = await adapter.listIds({ limit: 10_000 });

    expect(ids).toHaveLength(count);
    expect(ids).toEqual([...ids].sort());
    expect(new Set(ids).size).toBe(count);
    expect(listSpy).toHaveBeenCalledTimes(3);
  });

  it('stops at the limit, reading no further page', async () => {
    const { adapter, listSpy } = setup(
      Array.from({ length: FLEET_PAGE_SIZE * 3 }, (_, i) => robot(i, 'w1')),
    );

    const ids = await adapter.listIds({ limit: FLEET_PAGE_SIZE + 1 });

    expect(ids).toHaveLength(FLEET_PAGE_SIZE + 1);
    expect(ids[0]).toBe('rbt-sim-0000');
    expect(listSpy).toHaveBeenCalledTimes(2);
  });

  it('passes the site filter to the registry', async () => {
    const { adapter } = setup([robot(1, 'w1'), robot(2, 'w2'), robot(3, 'w1')]);

    expect(await adapter.listIds({ siteId: 'w1', limit: 100 })).toEqual([
      'rbt-sim-0001',
      'rbt-sim-0003',
    ]);
    expect(await adapter.listIds({ limit: 100 })).toHaveLength(3);
  });

  it('returns an empty list when nothing matches', async () => {
    const { adapter } = setup([robot(1, 'w1')]);

    expect(await adapter.listIds({ siteId: 'w9', limit: 100 })).toEqual([]);
  });

  it('tells whether a robot is registered', async () => {
    const { adapter } = setup([robot(1, 'w1')]);

    expect(await adapter.isRegistered('rbt-sim-0001')).toBe(true);
    expect(await adapter.isRegistered('rbt-sim-0002')).toBe(false);
  });

  it('tells which robots of a list are registered, on any page', async () => {
    const { adapter } = setup(
      Array.from({ length: FLEET_PAGE_SIZE + 5 }, (_, i) => robot(i, 'w1')),
    );

    expect(await adapter.registeredAmong(['rbt-sim-0001', 'rbt-ghost', 'rbt-sim-0204'])).toEqual(
      new Set(['rbt-sim-0001', 'rbt-sim-0204']),
    );
  });

  it('lets other registry errors through', async () => {
    const repository = new InMemoryRobotRepository();
    jest.spyOn(repository, 'findById').mockRejectedValue(new Error('db down'));
    const adapter = new FleetRegisteredRobots(
      new RobotRegistryService(repository, () => new Date()),
    );

    await expect(adapter.isRegistered('rbt-sim-0001')).rejects.toThrow('db down');
  });
});
