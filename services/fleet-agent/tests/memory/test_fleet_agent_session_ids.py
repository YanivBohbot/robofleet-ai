"""The memory's session id: a hash of the JWT `sub`, made on the server, never by the client."""

from strands.session import SnapshotSessionManager

from robofleet_fleet_agent.memory.session_ids import session_id


def test_the_id_is_a_stable_fixed_length_hash_never_the_raw_subject() -> None:
    sid = session_id("user-1234")
    assert sid.startswith("u2-")  # never "u-" again: those files cannot be loaded
    assert len(sid) == 3 + 32
    assert "user-1234" not in sid
    assert session_id("user-1234") == sid  # stable across requests and restarts
    assert session_id("user-1235") != sid


def test_the_id_is_a_valid_strands_session_id_whatever_the_subject() -> None:
    sid = session_id("a/b\\..")
    assert SnapshotSessionManager(sid).session_id == sid
    assert set(sid) <= set("abcdefu0123456789-")
