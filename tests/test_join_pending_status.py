import hashlib
from pathlib import Path
from typing import cast

import pytest

from fakeyou.api.schemas import SessionSnapshot
from fakeyou.config.identifiers import SessionId
from fakeyou.config.settings import Settings
from fakeyou.conversation.session import SessionConfig
from fakeyou.foundation.participation import TwinIdentity
from fakeyou.memory.persona import OperatorIdentity, PersonaProfile, memory_group_for
from fakeyou.observability.faults import FaultReporter
from fakeyou.observability.journal import Journal
from fakeyou.orchestration.join import _write_pending_status
from fakeyou.orchestration.join_context import PreparedJoin
from fakeyou.orchestration.join_types import JoinRequest
from fakeyou.persistence.ingestion_status import read_status, status_path
from fakeyou.worker.consumer import SnapshotStore
from tests._error_support import message_pattern
from tests._persistence_fakes import RecordingJournal


def _prepared(tmp_path: Path, profile: PersonaProfile | None) -> PreparedJoin:
    config = SessionConfig(
        owner_id=SessionId("demo_owner"),
        twin_id=SessionId("demo_twin"),
        meeting_id=SessionId("m-pending-status"),
        link="https://meet.google.com/abc-defg-hij",
        twin_name="Fakeyou Twin",
    )
    return PreparedJoin(
        request=JoinRequest(
            link=config.link,
            settings=Settings(),
            identity=OperatorIdentity(
                persona_path=None, owner_id="demo_owner", twin_id="demo_twin"
            ),
            audio_enabled=True,
        ),
        config=config,
        record_path=tmp_path / "record.jsonl",
        profile=profile,
        brief=None,
        meeting_context=None,
        identity=TwinIdentity(roster_name="Fakeyou Twin"),
    )


def _faults() -> FaultReporter:
    return FaultReporter(journal=cast(Journal, RecordingJournal()))


def test_pending_status_is_written_without_a_persona_from_the_config_ids(
    tmp_path: Path,
) -> None:
    prepared = _prepared(tmp_path, profile=None)

    ingest_requested, outcome, record_error = _write_pending_status(prepared, _faults())

    status = read_status(status_path(prepared.record_path))
    assert (ingest_requested, outcome, record_error) == (False, "not_requested", None)
    assert status is not None
    assert status.meeting_id == "m-pending-status"
    assert status.group_id == memory_group_for("demo_owner", "demo_twin")
    assert status.status == "not_requested"


def test_pending_status_with_a_persona_keeps_the_profile_group(tmp_path: Path) -> None:
    profile = PersonaProfile.model_validate(
        {
            "owner_id": "demo_owner",
            "twin_id": "demo_twin",
            "display_name": "Fakeyou Twin",
            "role": "project coordinator",
        }
    )
    prepared = _prepared(tmp_path, profile=profile)

    ingest_requested, outcome, record_error = _write_pending_status(prepared, _faults())

    status = read_status(status_path(prepared.record_path))
    assert (ingest_requested, outcome, record_error) == (False, "not_requested", None)
    assert status is not None
    assert status.group_id == profile.memory_group
    assert status.status == "not_requested"


async def test_persona_less_chain_passes_debrief_scope_validation(tmp_path: Path) -> None:
    from fakeyou.config.identifiers import SessionId
    from fakeyou.debrief.debrief_service import _validate_scope
    from fakeyou.worker.debrief import _operator

    prepared = _prepared(tmp_path, profile=None)
    _write_pending_status(prepared, _faults())
    store = _StubStore(
        SessionSnapshot(
            link=prepared.config.link,
            meeting_id="m-pending-status",
            owner_id="demo_owner",
            twin_id="demo_twin",
            twin_name="Fakeyou Twin",
            created_at="2026-12-09T19:20:34+00:00",
            snapshot_sha256=hashlib.sha256(b"m-pending-status").hexdigest(),
        )
    )

    operator = await _operator(cast(SnapshotStore, store), "m-pending-status")

    _validate_scope(prepared.record_path, None, operator, SessionId("m-pending-status"))


async def test_persona_less_chain_without_the_seeded_status_still_refuses(
    tmp_path: Path,
) -> None:
    from fakeyou.catalog.errors import ErrorCode, FakeYouError
    from fakeyou.config.identifiers import SessionId
    from fakeyou.debrief.debrief_service import _validate_scope
    from fakeyou.memory.persona import PersonaProfile as _Profile

    operator = _Profile.model_validate(
        {
            "owner_id": "demo_owner",
            "twin_id": "demo_twin",
            "display_name": "demo_twin",
            "role": "meeting participant",
        }
    )

    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.DEBRIEF_OWNERSHIP_UNVERIFIABLE)
    ):
        _validate_scope(tmp_path / "record.jsonl", None, operator, SessionId("m-pending-status"))


class _StubStore:
    def __init__(self, snapshot: SessionSnapshot) -> None:
        self._snapshot = snapshot

    async def load(self, _meeting_id: str) -> SessionSnapshot:
        return self._snapshot
