"""Event envelopes for robot.telemetry.v1 (ADR-0004), built to the contracts in
packages/event-contracts. Tests validate every emitted event against the generated Pydantic models.

Determinism: values are rounded to fixed precision and JSON is serialized with sorted keys and
compact separators, so the same run gives the same bytes on Windows and Linux.
"""

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

import numpy as np

from .ids import rfc3339_ms, unix_ms, uuid7
from .robot import Mode, Robot
from .scenario import Sensor

# 1.1: payload.boot_epoch (optional, ADR-0018). Declared even when a run has no boot epoch: this
# producer implements the 1.1 contract, where the field is optional.
SCHEMA_VERSION = "1.1"
MAX_BOOT_EPOCH = 2**53 - 1  # the contract's maximum (exact in every language)
PRODUCER_SERVICE = "python-simulator"
# The schema bounds yaw to +-3.14159266; rounding pi to 6 decimals would exceed it.
_YAW_LIMIT = 3.141592

Json = dict[str, Any]


def _round(value: float, digits: int) -> float:
    # `+ 0.0` turns -0.0 into 0.0, so the JSON never contains "-0.0".
    return round(value, digits) + 0.0


def _status(robot: Robot) -> str:
    # First, so that an operator always sees the stop, even on the dock.
    if robot.safety.emergency_stopped:
        return "EMERGENCY_STOPPED"
    if robot.state.mode is Mode.CHARGING:
        return "CHARGING"
    if robot.mission is not None:
        return "EXECUTING_MISSION"
    if abs(robot.state.linear_mps) > 0.01:
        return "MOVING"
    # Only when driven by hand: a robot that turns on the spot during its patrol stays IDLE.
    is_turning = robot.driving is not None and abs(robot.state.angular_radps) > 0.01
    return "MOVING" if is_turning else "IDLE"


def pose(robot: Robot) -> Json:
    """`Pose2D` of the contracts."""
    s = robot.state
    return {
        "frame_id": "map",
        "x_m": _round(s.x_m, 4),
        "y_m": _round(s.y_m, 4),
        "yaw_rad": max(-_YAW_LIMIT, min(_YAW_LIMIT, _round(s.yaw_rad, 6))),
    }


def velocity(robot: Robot) -> Json:
    """`Twist2D` of the contracts."""
    return {
        "linear_x_mps": _round(robot.state.linear_mps, 4),
        "angular_z_radps": _round(robot.state.angular_radps, 4),
    }


def _mission(robot: Robot) -> Json | None:
    if robot.mission is None:
        return None
    return {
        "mission_id": str(robot.mission.mission_id),
        "progress_percent": _round(robot.mission.progress_percent, 2),
    }


class EventFactory:
    """Builds envelopes. One per run; the per-robot sequence counters live here.

    `boot_epoch` (ADR-0018) identifies this producer run: the counters start at 0 on each run, so
    consumers order a robot's events by (boot_epoch, sequence). It is producer identity, like the
    instance id, and is injected (never read from a clock here). None leaves the field out.
    Not to be confused with `epoch`, the wall-clock instant of sim time 0.
    """

    def __init__(
        self,
        epoch: datetime,
        producer_instance: str,
        producer_version: str,
        correlation_id: str,
        boot_epoch: int | None = None,
    ) -> None:
        if boot_epoch is not None and not 0 <= boot_epoch <= MAX_BOOT_EPOCH:
            raise ValueError("boot_epoch must be an integer from 0 to 2^53 - 1")
        self._boot_epoch = boot_epoch
        self._epoch = epoch
        self._producer = {
            "service": PRODUCER_SERVICE,
            "instance_id": producer_instance,
            "version": producer_version,
        }
        self._correlation_id = correlation_id
        self._sequence: dict[str, int] = {}

    def next_sequence(self, robot_id: str) -> int:
        """One counter per robot, shared by telemetry and heartbeat (contract rule 7).

        It advances even when the event is then lost (network drop), so consumers see the gap.
        """
        value = self._sequence.get(robot_id, -1) + 1
        self._sequence[robot_id] = value
        return value

    def _boot(self) -> Json:
        return {} if self._boot_epoch is None else {"boot_epoch": self._boot_epoch}

    def _envelope(
        self,
        event_type: str,
        robot_id: str,
        now_ms: int,
        id_rng: np.random.Generator,
        payload: Json,
    ) -> Json:
        occurred = self._epoch + timedelta(milliseconds=now_ms)
        return {
            "event_id": uuid7(unix_ms(occurred), id_rng),
            "event_type": event_type,
            "schema_version": SCHEMA_VERSION,
            "occurred_at": rfc3339_ms(occurred),
            "producer": self._producer,
            "correlation_id": self._correlation_id,
            "causation_id": None,
            "aggregate_type": "robot",
            "aggregate_id": robot_id,
            "payload": payload,
        }

    def telemetry(
        self,
        robot: Robot,
        now_ms: int,
        id_rng: np.random.Generator,
        faulted: frozenset[Sensor],
    ) -> Json:
        s, rng = robot.state, robot.rng
        moving = abs(s.linear_mps)
        battery = None if Sensor.battery in faulted else _round(min(100.0, s.battery_pct), 2)
        temperature = None if Sensor.temperature in faulted else _round(s.temperature_c, 2)
        motor_current_a = 0.4 + 2.0 * moving
        payload: Json = {
            "robot_id": robot.robot_id,
            **self._boot(),
            "sequence": self.next_sequence(robot.robot_id),
            "pose": None if Sensor.pose in faulted else pose(robot),
            "velocity": None if Sensor.velocity in faulted else velocity(robot),
            "acceleration_mps2": _round(s.acceleration_mps2, 4),
            "battery": {
                "percentage": battery,
                "charging": s.mode is Mode.CHARGING,
                "voltage_v": None if battery is None else _round(22.0 + 0.04 * s.battery_pct, 3),
            },
            "temperature_c": temperature,
            "motors": [
                {
                    "motor_id": side,
                    "status": "OK",
                    "temperature_c": _round(s.temperature_c - 2.0 + float(rng.normal(0, 0.3)), 2),
                    "current_a": _round(motor_current_a + float(rng.normal(0, 0.05)), 3),
                }
                for side in ("wheel_left", "wheel_right")
            ],
            "joint_states": [],
            "system": {
                "cpu_percent": _clamp_pct(25.0 + 20.0 * moving + float(rng.normal(0, 3))),
                "memory_percent": _clamp_pct(48.0 + float(rng.normal(0, 1.5))),
                "network_latency_ms": _round(max(1.0, 15.0 + float(rng.normal(0, 4))), 2),
            },
            "connectivity": {
                "link_quality_percent": _clamp_pct(90.0 + float(rng.normal(0, 3))),
                "transport": "simulated",
            },
            "operational_status": _status(robot),
            "mission": _mission(robot),
            "error_codes": [],
            "sensor_faults": sorted(sensor.value for sensor in faulted),
        }
        return self._envelope("robot.telemetry.received", robot.robot_id, now_ms, id_rng, payload)

    def heartbeat(self, robot: Robot, now_ms: int, id_rng: np.random.Generator) -> Json:
        payload: Json = {
            "robot_id": robot.robot_id,
            **self._boot(),
            "sequence": self.next_sequence(robot.robot_id),
            "uptime_s": _round(now_ms / 1000, 3),
            "operational_status": _status(robot),
        }
        return self._envelope("robot.heartbeat.received", robot.robot_id, now_ms, id_rng, payload)


def _clamp_pct(value: float) -> float:
    return _round(min(100.0, max(0.0, value)), 2)


def serialize(event: Mapping[str, Any]) -> bytes:
    """Canonical JSON: sorted keys, compact separators, UTF-8. NaN/inf are refused."""
    text = json.dumps(
        event, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return text.encode("utf-8")
