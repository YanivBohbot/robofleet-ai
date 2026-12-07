"""Scenario files (YAML): seed, map, robots and failure timeline (ADR-0009).

The scenario is untrusted input, so it is validated strictly: unknown keys are errors, and every
rate must fit the fixed step exactly (no rounding of periods, which would break determinism).
"""

from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RobotId = Annotated[str, Field(pattern=r"^rbt-[a-z0-9-]{1,40}$")]
Point = tuple[float, float]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Pose(_Strict):
    x_m: float
    y_m: float
    yaw_rad: Annotated[float, Field(ge=-3.141592, le=3.141592)]


class MapSpec(_Strict):
    width_m: Annotated[float, Field(gt=0)]
    height_m: Annotated[float, Field(gt=0)]
    docks: Annotated[list[Point], Field(min_length=1)]
    waypoints: Annotated[dict[str, Point], Field(min_length=1)]


class RobotSpec(_Strict):
    robot_id: RobotId
    serial: Annotated[str, Field(min_length=1, max_length=64)]
    model: Annotated[str, Field(min_length=1)]
    start: Pose
    route: Annotated[list[str], Field(min_length=1, description="Waypoint names, looped.")]
    dock: Annotated[int, Field(ge=0, description="Index in map.docks.")] = 0


class Sensor(StrEnum):
    """Sensors that a sensor_fault can null out. The name is what appears in sensor_faults."""

    temperature = "temperature"
    battery = "battery"
    pose = "pose"
    velocity = "velocity"


class NetworkDrop(_Strict):
    type: Literal["network_drop"]
    at_s: Annotated[float, Field(ge=0)]
    duration_s: Annotated[float, Field(gt=0)]
    robot_id: RobotId


class SensorFault(_Strict):
    type: Literal["sensor_fault"]
    at_s: Annotated[float, Field(ge=0)]
    duration_s: Annotated[float, Field(gt=0)]
    robot_id: RobotId
    sensor: Sensor


Failure = Annotated[NetworkDrop | SensorFault, Field(discriminator="type")]


class Scenario(_Strict):
    name: Annotated[str, Field(min_length=1)]
    seed: Annotated[int, Field(ge=0)]
    epoch: datetime = Field(
        description="Wall-clock instant of sim time 0. occurred_at = epoch + t."
    )
    site: Annotated[str, Field(min_length=1)]
    dt_ms: Annotated[int, Field(gt=0, le=1000)] = 50
    real_time_factor: Annotated[float, Field(ge=0)] = 1.0
    telemetry_hz: Annotated[float, Field(gt=0)] = 2.0
    heartbeat_hz: Annotated[float, Field(gt=0)] = 1.0
    ambient_temperature_c: float = 22.0
    map: MapSpec
    robots: Annotated[list[RobotSpec], Field(min_length=1)]
    failures: list[Failure] = Field(default_factory=list)

    @field_validator("epoch")
    @classmethod
    def _epoch_is_utc_ms(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() != UTC.utcoffset(None):
            raise ValueError("epoch must be a UTC timestamp (ending in Z)")
        if value.microsecond % 1000:
            raise ValueError("epoch must have at most millisecond precision")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _consistent(self) -> "Scenario":
        steps_per_s = 1000 / self.dt_ms
        for name, hz in (("telemetry_hz", self.telemetry_hz), ("heartbeat_hz", self.heartbeat_hz)):
            period = steps_per_s / hz
            if period < 1 or period != int(period):
                raise ValueError(f"{name}={hz} is not a whole number of {self.dt_ms} ms steps")
        ids = [r.robot_id for r in self.robots]
        if len(set(ids)) != len(ids):
            raise ValueError("robot_id values must be unique")
        if len({r.serial for r in self.robots}) != len(self.robots):
            raise ValueError("serial values must be unique")
        for robot in self.robots:
            unknown = [w for w in robot.route if w not in self.map.waypoints]
            if unknown:
                raise ValueError(f"{robot.robot_id}: unknown waypoints {unknown}")
            if robot.dock >= len(self.map.docks):
                raise ValueError(f"{robot.robot_id}: dock index {robot.dock} does not exist")
        for failure in self.failures:
            if failure.robot_id not in ids:
                raise ValueError(f"failure targets unknown robot {failure.robot_id}")
        return self

    def period_steps(self, hz: float) -> int:
        return int(1000 / self.dt_ms / hz)


def load_scenario(path: Path) -> Scenario:
    """Read a scenario file. yaml.safe_load only: the file is data, never code."""
    with path.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    return Scenario.model_validate(raw)
