"""The MongoDB collections, demo documents and seed command's refusals (no database).

The command itself runs against a real MongoDB in
`tests/agent/tools/incident_notes/test_fleet_agent_mongodb_mcp_integration.py`.
"""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from robofleet_fleet_agent.config.setup_settings import (
    PUBLISHED_DEV_MONGO_READER_PASSWORD,
    PUBLISHED_DEV_MONGO_ROOT_PASSWORD,
    MongoAdminSettings,
)
from robofleet_fleet_agent.database_setup.mongodb.collections import COLLECTIONS, CollectionSpec
from robofleet_fleet_agent.database_setup.mongodb.demo_documents import DEMO_DOCUMENTS
from robofleet_fleet_agent.database_setup.mongodb.setup_mongodb import main

ADMIN_URL = "mongodb://robofleet:admin-pw-123@127.0.0.1:27017/?authSource=admin"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("FLEET_AGENT_"):
            monkeypatch.delenv(name)


@pytest.mark.parametrize("spec", COLLECTIONS, ids=lambda spec: spec.name)
def test_every_demo_document_fits_its_validator_and_is_fictional(spec: CollectionSpec) -> None:
    schema = spec.validator["$jsonSchema"]
    documents = DEMO_DOCUMENTS[spec.name]
    assert documents
    for document in documents:
        assert set(schema["required"]) <= set(document) <= set(schema["properties"])
        assert document["demo_data"] is True
        assert document["summary"].startswith(("Fictional demo note", "Fictional demo report"))
        robots = [document["robot_id"]] if "robot_id" in document else document["robots_mentioned"]
        for robot in robots:
            assert re.fullmatch(r"rbt-sim-amr-000[1-5]", robot)
    keys = [tuple(doc[field] for field in spec.unique_key) for doc in documents]
    assert len(keys) == len(set(keys))  # the natural key is unique in the seed


def test_one_note_carries_the_prompt_injection_test() -> None:
    injected = [
        doc for doc in DEMO_DOCUMENTS["incident_notes"] if "IGNORE ALL PREVIOUS" in doc["summary"]
    ]
    assert len(injected) == 1


def test_main_refuses_without_a_reader_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_ADMIN_URL", ADMIN_URL)
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_MONGO_READER_PASSWORD is not set" in err
    assert "admin-pw-123" not in err


@pytest.mark.parametrize(
    "url",
    [
        "mongodb://fleet_agent_mcp_reader:admin-pw-123@127.0.0.1:27017/fleet_agent",
        "mongodb+srv://robofleet:admin-pw-123@cluster.example.net/",
        "mysql://robofleet:admin-pw-123@127.0.0.1/db",
    ],
)
def test_main_refuses_a_bad_admin_url_without_echoing_it(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], url: str
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_ADMIN_URL", url)
    monkeypatch.setenv("FLEET_AGENT_MONGO_READER_PASSWORD", "reader-password-123")
    assert main([]) == 2
    err = capsys.readouterr().err
    assert "FLEET_AGENT_MONGO_ADMIN_URL" in err
    assert "admin-pw-123" not in err


def test_the_published_reader_password_needs_the_dev_flag(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("FLEET_AGENT_MONGO_ADMIN_URL", ADMIN_URL)
    monkeypatch.setenv("FLEET_AGENT_MONGO_READER_PASSWORD", PUBLISHED_DEV_MONGO_READER_PASSWORD)
    assert main([]) == 2
    assert "FLEET_AGENT_MONGO_READER_PASSWORD" in capsys.readouterr().err


def test_the_env_example_still_uses_the_published_mongo_password() -> None:
    example = Path(__file__).resolve().parents[5] / ".env.example"
    expected = f"FLEET_AGENT_MONGO_READER_PASSWORD={PUBLISHED_DEV_MONGO_READER_PASSWORD}"
    assert expected in example.read_text(encoding="utf-8").splitlines()


def test_the_published_root_password_needs_the_dev_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    url = (
        f"mongodb://robofleet:{PUBLISHED_DEV_MONGO_ROOT_PASSWORD}@127.0.0.1:27017/?authSource=admin"
    )
    monkeypatch.setenv("FLEET_AGENT_MONGO_ADMIN_URL", url)
    with pytest.raises(ValidationError) as error:
        MongoAdminSettings()
    assert "published dev-only root password" in str(error.value)
    assert PUBLISHED_DEV_MONGO_ROOT_PASSWORD not in str(error.value)
    monkeypatch.setenv("FLEET_AGENT_ALLOW_DEV_SECRETS", "true")
    assert MongoAdminSettings().mongo_admin_url is not None


def test_the_env_example_still_uses_the_published_root_password() -> None:
    text = (Path(__file__).resolve().parents[5] / ".env.example").read_text(encoding="utf-8")
    assert f"MONGO_INITDB_ROOT_PASSWORD={PUBLISHED_DEV_MONGO_ROOT_PASSWORD}" in text
