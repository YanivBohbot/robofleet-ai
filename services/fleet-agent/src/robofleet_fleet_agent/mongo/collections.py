"""The collections of the fleet agent's MongoDB database, with their validators and indexes.

Role in the architecture: the "schema" of the document store the MongoDB MCP tools read
(ADR-0019). `mongo/apply.py` creates each collection with a `$jsonSchema` validator (or updates
the validator with `collMod`), so even the seed command cannot store a malformed document.

Two collections, both FICTIONAL demo data for the simulated robots rbt-sim-amr-0001..0005:
- `incident_notes`: short free-text notes about a robot incident (a stop, a sensor fault...);
- `shift_reports`: a supervisor's summary of one shift in one warehouse zone.
"""

from dataclasses import dataclass
from typing import Any

ROBOT_ID_PATTERN = "^rbt-[a-z0-9-]{1,40}$"
INCIDENT_SEVERITIES = ("info", "minor", "major")
INCIDENT_CATEGORIES = ("navigation", "battery", "sensor", "motor", "safety_stop", "network")
SHIFTS = ("morning", "afternoon", "night")


@dataclass(frozen=True)
class CollectionSpec:
    name: str
    validator: dict[str, Any]
    unique_key: tuple[str, ...]  # natural key: the seed upserts on it, a unique index enforces it


def _text(max_length: int) -> dict[str, Any]:
    return {"bsonType": "string", "minLength": 1, "maxLength": max_length}


INCIDENT_NOTES = CollectionSpec(
    name="incident_notes",
    validator={
        "$jsonSchema": {
            "bsonType": "object",
            "additionalProperties": False,
            "required": [
                "robot_id",
                "occurred_at",
                "severity",
                "category",
                "summary",
                "reported_by",
                "demo_data",
            ],
            "properties": {
                "_id": {"bsonType": "objectId"},
                "robot_id": {"bsonType": "string", "pattern": ROBOT_ID_PATTERN},
                "occurred_at": {"bsonType": "date"},
                # bsonType beside enum: the MCP server's `collection-schema` reads the validator
                # and lists only typed fields.
                "severity": {"bsonType": "string", "enum": list(INCIDENT_SEVERITIES)},
                "category": {"bsonType": "string", "enum": list(INCIDENT_CATEGORIES)},
                "summary": _text(500),
                "reported_by": _text(64),
                "demo_data": {"bsonType": "bool"},
            },
        }
    },
    unique_key=("robot_id", "occurred_at", "category"),
)

SHIFT_REPORTS = CollectionSpec(
    name="shift_reports",
    validator={
        "$jsonSchema": {
            "bsonType": "object",
            "additionalProperties": False,
            "required": [
                "shift_date",
                "shift",
                "zone",
                "summary",
                "robots_mentioned",
                "author",
                "demo_data",
            ],
            "properties": {
                "_id": {"bsonType": "objectId"},
                "shift_date": {"bsonType": "date"},
                "shift": {"bsonType": "string", "enum": list(SHIFTS)},
                "zone": _text(40),
                "summary": _text(800),
                "robots_mentioned": {
                    "bsonType": "array",
                    "maxItems": 10,
                    "items": {"bsonType": "string", "pattern": ROBOT_ID_PATTERN},
                },
                "author": _text(64),
                "demo_data": {"bsonType": "bool"},
            },
        }
    },
    unique_key=("shift_date", "shift", "zone"),
)

COLLECTIONS = (INCIDENT_NOTES, SHIFT_REPORTS)
