"""Simulation engine: steps every robot on the SimClock and emits telemetry and heartbeats.

Determinism (ADR-0009, plan rules):
- each robot gets its own seeded generators, derived from (scenario seed, robot index); the id
  generator also takes the injected boot epoch when there is one (ADR-0018), so restarts never
  reuse an event_id (up to a 74-bit random collision);
- the run order is fixed: robots in scenario order, telemetry before heartbeat within a step;
- no wall clock, no OS randomness, no iteration over unordered collections.
"""

from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .clock import SimClock
from .event_outputs import TelemetrySink
from .events import EventFactory, serialize
from .ids import unix_ms, uuid7
from .robot import Robot
from .scenario import NetworkDrop, Scenario, Sensor, SensorFault

# SeedSequence spawn keys: one stream for physics/noise, one for ids, per robot.
_PHYSICS, _IDS = 0, 1
_RUN_STREAM = 0xC0FFEE
# Domain tag of the boot-epoch id stream. A non-zero word before the epoch matters: SeedSequence
# zero-pads its entropy, so [seed, index, 0] would equal [seed, index].
_BOOT_IDS = 0xB007


def _id_seed(
    scenario_seed: int, index: int, spawned: np.random.SeedSequence, boot_epoch: int | None
) -> np.random.SeedSequence:
    """The seed of a robot's event_id stream.

    Without a boot epoch: the spawned child of (seed, index), unchanged, so the golden run keeps
    its bytes. With one (ADR-0018): a stream keyed by (seed, index, boot epoch), so a restarted
    producer, whose occurred_at times repeat (fixed scenario epoch), does not reuse an event_id
    while the same boot epoch still replays the same ids. The physics stream never depends on it.
    """
    if boot_epoch is None:
        return spawned
    return np.random.SeedSequence([scenario_seed, index, _BOOT_IDS, boot_epoch])


def run_correlation_id(scenario: Scenario) -> str:
    """The correlation_id of every event of a run: seeded, so a run is reproducible. Exposed so the
    startup registration and the logs can carry the same id before the run starts."""
    run_rng = np.random.Generator(
        np.random.PCG64(np.random.SeedSequence([scenario.seed, _RUN_STREAM]))
    )
    return uuid7(unix_ms(scenario.epoch), run_rng)


@dataclass(frozen=True)
class RunStats:
    steps: int
    emitted: int
    dropped: int


class Simulation:
    def __init__(
        self,
        scenario: Scenario,
        sink: TelemetrySink,
        *,
        producer_instance: str = "sim-1",
        producer_version: str = "0.1.0",
        real_time_factor: float | None = None,
        boot_epoch: int | None = None,
    ) -> None:
        """`boot_epoch`: payload.boot_epoch of every event (ADR-0018), injected by the caller (the
        Kafka mode uses its start time in Unix ms). None (the default) leaves it out, so a run
        stays a pure function of the scenario."""
        self.scenario = scenario
        self.sink = sink
        rtf = scenario.real_time_factor if real_time_factor is None else real_time_factor
        self.clock = SimClock(dt_ms=scenario.dt_ms, real_time_factor=rtf)
        self.events = EventFactory(
            epoch=scenario.epoch,
            producer_instance=producer_instance,
            producer_version=producer_version,
            correlation_id=run_correlation_id(scenario),
            boot_epoch=boot_epoch,
        )
        self.robots: list[Robot] = []
        self._id_rngs: list[np.random.Generator] = []
        bounds = (scenario.map.width_m, scenario.map.height_m)
        for index, spec in enumerate(scenario.robots):
            physics_seed, spawned_id_seed = np.random.SeedSequence([scenario.seed, index]).spawn(2)
            id_seed = _id_seed(scenario.seed, index, spawned_id_seed, boot_epoch)
            self.robots.append(
                Robot(
                    spec=spec,
                    waypoints=scenario.map.waypoints,
                    dock=scenario.map.docks[spec.dock],
                    bounds=bounds,
                    ambient_c=scenario.ambient_temperature_c,
                    rng=np.random.Generator(np.random.PCG64(physics_seed)),
                )
            )
            self._id_rngs.append(np.random.Generator(np.random.PCG64(id_seed)))
        self._telemetry_every = scenario.period_steps(scenario.telemetry_hz)
        self._heartbeat_every = scenario.period_steps(scenario.heartbeat_hz)
        # The command channel looks at the robots here (ADR-0026). It must not wait.
        self.before_step: Callable[[], None] | None = None
        # Same rule. Here it sees the result of the step at once (ADR-0027).
        self.after_step: Callable[[], None] | None = None

    def is_online(self, robot_id: str) -> bool:
        """False during a simulated network drop of this robot."""
        online, _ = self._active(robot_id, self.clock.now_ms)
        return online

    def _active(self, robot_id: str, now_ms: int) -> tuple[bool, frozenset[Sensor]]:
        """(network up?, faulted sensors) for a robot at an instant. Windows are [start, end)."""
        online, faulted = True, set[Sensor]()
        for failure in self.scenario.failures:
            if failure.robot_id != robot_id:
                continue
            start_ms = round(failure.at_s * 1000)
            if not start_ms <= now_ms < start_ms + round(failure.duration_s * 1000):
                continue
            if isinstance(failure, NetworkDrop):
                online = False
            elif isinstance(failure, SensorFault):
                faulted.add(failure.sensor)
        return online, frozenset(faulted)

    async def run(self, duration_s: float) -> RunStats:
        """Run for `duration_s` of simulated time, then close the sink."""
        total_steps = round(duration_s * 1000 / self.clock.dt_ms)
        emitted = dropped = 0
        try:
            for _ in range(total_steps):
                await self.clock.tick()
                if self.before_step is not None:
                    self.before_step()
                step, now_ms = self.clock.step_index, self.clock.now_ms
                for robot, id_rng in zip(self.robots, self._id_rngs, strict=True):
                    robot.step(self.clock.dt_s)
                    online, faulted = self._active(robot.robot_id, now_ms)
                    batch = []
                    if step % self._telemetry_every == 0:
                        batch.append(self.events.telemetry(robot, now_ms, id_rng, faulted))
                    if step % self._heartbeat_every == 0:
                        batch.append(self.events.heartbeat(robot, now_ms, id_rng))
                    # During a network drop the robot keeps running and its events are built
                    # (sequence numbers advance), but they never leave the robot: no backfill.
                    for event in batch:
                        if online:
                            await self.sink.send(robot.robot_id, serialize(event))
                            emitted += 1
                        else:
                            dropped += 1
                if self.after_step is not None:
                    self.after_step()
        finally:
            await self.sink.close()
        return RunStats(steps=total_steps, emitted=emitted, dropped=dropped)
