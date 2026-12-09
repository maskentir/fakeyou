from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import SessionId
from fakeyou.config.settings import Settings
from fakeyou.debrief.register import MeetingScope, records_from_report
from fakeyou.memory.forget import forget_meeting_files
from fakeyou.memory.persona import PersonaProfile
from fakeyou.persistence.action_lifecycle import (
    lifecycle_path,
    read_lifecycle,
    set_lifecycle_state,
)
from fakeyou.persistence.files import write_atomically
from fakeyou.persistence.layout import MeetingDir
from tests._debrief_support import item, report_for
from tests._error_support import message_pattern
from tests._session_status_fakes import MemorySessionStatus
from tests.test_api_debrief import _seed_record
from tests.test_api_memory import MemoryHarness


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def _seed_brief(api: MemoryHarness, meeting_id: str) -> dict[str, str]:
    record = _seed_record(api, meeting_id)
    items = [
        item(1, kind="action_item", text="Send the checklist to the vendor.", status="stated"),
        item(
            1, kind="action_item", text="Confirm the deadline with the owner.", status="needs_owner"
        ),
        item(
            1,
            kind="decision_claim",
            text="The owner must decide the deadline.",
            status="needs_owner",
        ),
        item(1, kind="owner_decision", text="Launch date is undecided.", status="uncertain"),
        item(1, kind="open_question", text="Who owns the checklist?", status="needs_owner"),
        item(1, kind="proposal", text="Propose a Friday launch.", status="proposed"),
    ]
    report = report_for(
        record,
        owner_id="demo_owner",
        twin_id="demo_twin",
        meeting_id=meeting_id,
        items=items,
    )
    artifact = MeetingDir(api.settings.paths.record_dir, SessionId(meeting_id)).debrief_json
    write_atomically(artifact, report.model_dump_json().encode("utf-8"))
    return {
        record.text: record.record_id
        for record in records_from_report(
            MeetingScope(
                owner_id="demo_owner",
                twin_id="demo_twin",
                meeting_id=meeting_id,
                created_at="2026-01-01T00:00:00+00:00",
            ),
            report,
        )
    }


async def test_brief_partitions_items_and_excludes_done_and_proposals(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    ids = _seed_brief(api, "m-1")

    done = await api.post(
        f"/v1/sessions/m-1/action-items/{ids['Send the checklist to the vendor.']}/state",
        json={"state": "done"},
    )
    assert done.status_code == 200
    assert done.json()["state"] == "done"

    brief = (await api.get("/v1/twins/demo_twin/chief-of-staff-brief")).json()

    assert [row["text"] for row in brief["action_items"]] == [
        "Confirm the deadline with the owner."
    ]
    assert brief["action_items"][0]["lifecycle_state"] == "open"
    assert {row["text"] for row in brief["decisions"]} == {
        "The owner must decide the deadline.",
        "Launch date is undecided.",
    }
    assert [row["text"] for row in brief["open_questions"]] == ["Who owns the checklist?"]
    assert brief["coverage"][0]["meeting_id"] == "m-1"


async def test_action_item_state_post_rejects_foreign_and_unknown_items(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    ids = _seed_brief(api, "m-1")
    api.seed_session("m-2", owner_id="other_owner")
    _seed_brief(api, "m-2")

    foreign = await api.post(
        f"/v1/sessions/m-2/action-items/{ids['Send the checklist to the vendor.']}/state",
        json={"state": "done"},
    )
    unknown = await api.post(
        f"/v1/sessions/m-1/action-items/{'0' * 32}/state",
        json={"state": "done"},
    )

    assert foreign.status_code == 404
    assert unknown.status_code == 404


async def test_brief_for_a_twin_without_sessions_is_empty(api: MemoryHarness) -> None:
    response = await api.get("/v1/twins/demo_twin/chief-of-staff-brief")
    ghost = await api.get("/v1/twins/ghost-twin/chief-of-staff-brief")

    assert response.status_code == 200
    assert response.json()["action_items"] == []
    assert response.json()["coverage"] == []
    assert ghost.status_code != 200
    assert ghost.json()["error"]["code"] == "twin.unknown"


def test_lifecycle_roundtrip_and_corruption(tmp_path: Path) -> None:
    record = tmp_path / "m-1" / "record.jsonl"
    record.parent.mkdir(parents=True)
    record.write_text("")
    (record.parent / "debrief.json").write_text("{}")

    entry = set_lifecycle_state(record, "a" * 32, "done", updated_by="demo_owner")
    loaded = read_lifecycle(lifecycle_path(record))

    assert entry.state == "done"
    assert loaded.items["a" * 32].updated_by == "demo_owner"

    lifecycle_path(record).write_text("{corrupt")
    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.DEBRIEF_ACTION_LIFECYCLE_CORRUPT)
    ) as caught:
        read_lifecycle(lifecycle_path(record))
    assert caught.value.code is ErrorCode.DEBRIEF_ACTION_LIFECYCLE_CORRUPT


async def test_forget_purges_the_lifecycle_sidecar(settings: Settings) -> None:
    record = MeetingDir(settings.paths.record_dir, SessionId("m-9")).record
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("")
    record.with_name("debrief.json").write_text("{}")
    set_lifecycle_state(record, "b" * 32, "done", updated_by="demo_owner")
    assert lifecycle_path(record).exists()

    profile = PersonaProfile(
        owner_id=SessionId("demo_owner"),
        twin_id=SessionId("demo_twin"),
        display_name="Demo Twin",
        role="Project coordinator",
    )
    await forget_meeting_files(settings, profile, SessionId("m-9"), MemorySessionStatus())

    assert not lifecycle_path(record).exists()


async def test_brief_excludes_the_selected_meeting_but_keeps_its_coverage(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    _seed_brief(api, "m-1")

    brief = (await api.get("/v1/twins/demo_twin/chief-of-staff-brief?meeting_id=m-1")).json()

    assert brief["meeting_id"] == "m-1"
    assert brief["action_items"] == []
    assert brief["decisions"] == []
    assert brief["coverage"][0]["meeting_id"] == "m-1"


async def test_brief_surfaces_a_corrupt_lifecycle_sidecar_and_defaults_open(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    _seed_brief(api, "m-1")
    record = MeetingDir(api.settings.paths.record_dir, SessionId("m-1")).record
    lifecycle_path(record).write_text("{corrupt")

    brief = (await api.get("/v1/twins/demo_twin/chief-of-staff-brief")).json()

    assert brief["corrupt_meetings"] == ["m-1"]
    assert {row["text"] for row in brief["action_items"]} == {
        "Send the checklist to the vendor.",
        "Confirm the deadline with the owner.",
    }


async def test_brief_shows_missing_coverage_for_a_meeting_without_a_debrief(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    _seed_brief(api, "m-1")
    api.seed_session("m-2")
    _seed_record(api, "m-2")

    brief = (await api.get("/v1/twins/demo_twin/chief-of-staff-brief")).json()
    by_meeting = {row["meeting_id"]: row for row in brief["coverage"]}

    assert by_meeting["m-2"]["debrief"] == "missing"
    assert by_meeting["m-2"]["record_count"] == 0


async def test_post_state_rejects_non_action_items_and_stale_reports(
    api: MemoryHarness,
) -> None:
    api.seed_session("m-1")
    ids = _seed_brief(api, "m-1")

    kind_rejected = await api.post(
        f"/v1/sessions/m-1/action-items/{ids['The owner must decide the deadline.']}/state",
        json={"state": "done"},
    )
    assert kind_rejected.status_code == 404

    record = MeetingDir(api.settings.paths.record_dir, SessionId("m-1")).record
    with record.open("a", encoding="utf-8") as handle:
        handle.write(record.read_text().splitlines()[-1] + "\n-extra\n")
    stale = await api.post(
        f"/v1/sessions/m-1/action-items/{ids['Send the checklist to the vendor.']}/state",
        json={"state": "done"},
    )
    assert stale.status_code == 404


async def test_a_done_item_can_be_reopened(api: MemoryHarness) -> None:
    api.seed_session("m-1")
    ids = _seed_brief(api, "m-1")
    target = ids["Send the checklist to the vendor."]

    await api.post(f"/v1/sessions/m-1/action-items/{target}/state", json={"state": "done"})
    reopened = await api.post(
        f"/v1/sessions/m-1/action-items/{target}/state", json={"state": "open"}
    )
    brief = (await api.get("/v1/twins/demo_twin/chief-of-staff-brief")).json()

    assert reopened.status_code == 200
    assert "Send the checklist to the vendor." in {row["text"] for row in brief["action_items"]}
