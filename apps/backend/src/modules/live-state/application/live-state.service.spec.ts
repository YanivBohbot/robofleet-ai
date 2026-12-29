import {
  LiveSnapshotTooLargeError,
  LiveStateUnavailableError,
  RobotNotRegisteredError,
} from '../domain/errors';
import type { LiveHashV1 } from '../domain/live-hash';
import { unknownLiveState } from '../domain/live-state';
import { LiveStateService, MAX_LIVE_SNAPSHOT_ROBOTS } from './live-state.service';
import type { LiveStateReader, RegisteredRobotQuery, RegisteredRobots } from './ports';

const NOW = new Date('2026-12-09T10:00:00.000Z');

const HASH: LiveHashV1 = {
  connectivity: 'ONLINE',
  battery_percentage: '80',
  last_seen_at: '2026-12-09T09:59:59.500Z',
  last_sequence: '7',
  updated_at: '2026-12-09T09:59:59.510Z',
};
/** What a stopped worker leaves behind: ONLINE, last written 11 s before NOW. */
const ABANDONED_HASH: LiveHashV1 = { ...HASH, updated_at: '2026-12-09T09:59:49.000Z' };

/** Registered robots by site, ordered by robot_id like the fleet registry. */
class FakeRegistry implements RegisteredRobots {
  readonly queries: RegisteredRobotQuery[] = [];

  constructor(readonly robots: Record<string, string> = {}) {}

  listIds(query: RegisteredRobotQuery): Promise<string[]> {
    this.queries.push(query);
    return Promise.resolve(
      Object.entries(this.robots)
        .filter(([, site]) => query.siteId === undefined || site === query.siteId)
        .map(([id]) => id)
        .sort()
        .slice(0, query.limit),
    );
  }

  isRegistered(robotId: string): Promise<boolean> {
    return Promise.resolve(Object.hasOwn(this.robots, robotId));
  }
}

/** Plays Redis: hashes by robot_id, including some for robots the registry does not know. */
class FakeReader implements LiveStateReader {
  readonly reads: (readonly string[])[] = [];
  failure: Error | undefined;

  constructor(readonly hashes: Record<string, LiveHashV1> = {}) {}

  readMany(robotIds: readonly string[]): Promise<Map<string, LiveHashV1 | null>> {
    this.reads.push(robotIds);
    if (this.failure !== undefined) {
      return Promise.reject(this.failure);
    }
    return Promise.resolve(new Map(robotIds.map((id) => [id, this.hashes[id] ?? null])));
  }
}

function setup(robots: Record<string, string>, hashes: Record<string, LiveHashV1> = {}) {
  const registry = new FakeRegistry(robots);
  const reader = new FakeReader(hashes);
  const clock = jest.fn(() => NOW);
  const service = new LiveStateService(registry, reader, clock);
  return { registry, reader, clock, service };
}

describe('LiveStateService.list (snapshot of every registered robot)', () => {
  it('returns every registered robot in robot_id order, UNKNOWN when it has no hash', async () => {
    const { service } = setup({ 'rbt-b': 'w1', 'rbt-a': 'w1' }, { 'rbt-b': HASH });

    const snapshot = await service.list({});

    expect(snapshot.generatedAt).toEqual(NOW);
    expect(snapshot.items.map((s) => [s.robotId, s.connectivity])).toEqual([
      ['rbt-a', 'UNKNOWN'],
      ['rbt-b', 'ONLINE'],
    ]);
    expect(snapshot.items[0]).toEqual(unknownLiveState('rbt-a'));
    expect(snapshot.items[1]?.batteryPercentage).toBe(80);
  });

  it('returns STALE for an ONLINE robot that nobody updates, with one time for the snapshot', async () => {
    const { service, clock } = setup(
      { 'rbt-a': 'w1', 'rbt-b': 'w1' },
      { 'rbt-a': ABANDONED_HASH, 'rbt-b': HASH },
    );

    const snapshot = await service.list({});

    expect(snapshot.items.map((s) => s.connectivity)).toEqual(['STALE', 'ONLINE']);
    expect(clock).toHaveBeenCalledTimes(1);
  });

  it('never returns a hash of a robot the registry does not know', async () => {
    const { service, reader } = setup({ 'rbt-a': 'w1' }, { 'rbt-a': HASH, 'rbt-ghost': HASH });

    const snapshot = await service.list({});

    expect(snapshot.items.map((s) => s.robotId)).toEqual(['rbt-a']);
    expect(reader.reads).toEqual([['rbt-a']]);
  });

  it('filters by site through the registry', async () => {
    const { service, registry } = setup(
      { 'rbt-a': 'w1', 'rbt-b': 'w2', 'rbt-c': 'w1' },
      { 'rbt-b': HASH },
    );

    const snapshot = await service.list({ siteId: 'w1' });

    expect(snapshot.items.map((s) => s.robotId)).toEqual(['rbt-a', 'rbt-c']);
    expect(registry.queries).toEqual([{ siteId: 'w1', limit: MAX_LIVE_SNAPSHOT_ROBOTS + 1 }]);
  });

  it('reads all the hashes in one call to the reader', async () => {
    const { service, reader } = setup({ 'rbt-a': 'w1', 'rbt-b': 'w1', 'rbt-c': 'w1' });

    await service.list({});

    expect(reader.reads).toEqual([['rbt-a', 'rbt-b', 'rbt-c']]);
  });

  it('returns an empty snapshot when no robot matches', async () => {
    const { service } = setup({ 'rbt-a': 'w1' });

    expect(await service.list({ siteId: 'nowhere' })).toEqual({ items: [], generatedAt: NOW });
  });

  it('fails (never truncates) when more robots match than the snapshot cap', async () => {
    const robots = Object.fromEntries(
      Array.from({ length: MAX_LIVE_SNAPSHOT_ROBOTS + 1 }, (_, i) => [
        `rbt-${String(i).padStart(5, '0')}`,
        'w1',
      ]),
    );
    const { service, reader } = setup(robots);

    await expect(service.list({})).rejects.toBeInstanceOf(LiveSnapshotTooLargeError);
    expect(reader.reads).toEqual([]);
  });

  it('accepts exactly the cap', async () => {
    const robots = Object.fromEntries(
      Array.from({ length: MAX_LIVE_SNAPSHOT_ROBOTS }, (_, i) => [`rbt-${String(i)}`, 'w1']),
    );
    const { service } = setup(robots);

    expect((await service.list({})).items).toHaveLength(MAX_LIVE_SNAPSHOT_ROBOTS);
  });

  it('propagates LiveStateUnavailableError when the store cannot be read', async () => {
    const { service, reader } = setup({ 'rbt-a': 'w1' });
    reader.failure = new LiveStateUnavailableError();

    await expect(service.list({})).rejects.toBeInstanceOf(LiveStateUnavailableError);
  });
});

describe('LiveStateService.get (one robot)', () => {
  it('returns the live state of a registered robot', async () => {
    const { service, reader } = setup({ 'rbt-a': 'w1' }, { 'rbt-a': HASH });

    const state = await service.get('rbt-a');

    expect(state.connectivity).toBe('ONLINE');
    expect(state.lastSeenAt).toBe(HASH.last_seen_at);
    expect(reader.reads).toEqual([['rbt-a']]);
  });

  it('returns STALE for an ONLINE robot that nobody updates', async () => {
    const { service } = setup({ 'rbt-a': 'w1' }, { 'rbt-a': ABANDONED_HASH });

    expect((await service.get('rbt-a')).connectivity).toBe('STALE');
  });

  it('returns UNKNOWN for a registered robot without a hash', async () => {
    const { service } = setup({ 'rbt-a': 'w1' });

    expect(await service.get('rbt-a')).toEqual(unknownLiveState('rbt-a'));
  });

  it('rejects an unregistered robot, even when a hash exists for it, without reading Redis', async () => {
    const { service, reader } = setup({}, { 'rbt-ghost': HASH });

    await expect(service.get('rbt-ghost')).rejects.toEqual(
      new RobotNotRegisteredError('rbt-ghost'),
    );
    expect(reader.reads).toEqual([]);
  });

  it('propagates LiveStateUnavailableError when the store cannot be read', async () => {
    const { service, reader } = setup({ 'rbt-a': 'w1' });
    reader.failure = new LiveStateUnavailableError();

    await expect(service.get('rbt-a')).rejects.toBeInstanceOf(LiveStateUnavailableError);
  });
});
