import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import cast

import pytest
from procrastinate.testing import InMemoryConnector

from fakeyou.config.identifiers import SessionId
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import APPROVAL_BACKFILL_TASK, LINEAGE_TASK, JobQueue, build_job_queue
from fakeyou.debrief.approval_backfill import ApprovalModel
from fakeyou.debrief.debrief import read_debrief
from fakeyou.debrief.debrief_service import DebriefOutcome
from fakeyou.debrief.lineage_suggest import LineagePorts
from fakeyou.debrief.lineage_suggestions import read_suggestions
from fakeyou.transport.streams import StreamTransport
from fakeyou.worker.consumer import SnapshotStore
from fakeyou.worker.debrief import DebriefDeps, DebriefJob, DebriefWorker
from fakeyou.worker.lineage import LineageDeps, LineageWorker, MeetingDirectory
from tests.test_api_memory import MemoryHarness
from tests.test_approval_backfill import ScriptedApproval
from tests.test_decisions import FIRST, SECOND
from tests.test_lineage import EARLY, LATE, OWNER, TWIN, seed
from tests.test_lineage_suggest import (
    IDENTITY,
    SCOPES,
    HashEmbedder,
    ScriptedModel,
    paths,
    postgres_versus_mysql,
)
from tests.test_worker_job_consumers import EmptyStore, StreamDouble


@dataclass(frozen=True)
class Meeting:
    meeting_id: str
    owner_id: str
    twin_id: str
    created_at: str


class Directory:
    def __init__(self, *meetings: Meeting) -> None:
        self._meetings = {meeting.meeting_id: meeting for meeting in meetings}

    async def load(self, meeting_id: str) -> Meeting | None:
        return self._meetings.get(meeting_id)

    async def list_for(self, owner_id: str) -> list[Meeting]:
        return [meeting for meeting in self._meetings.values() if meeting.owner_id == owner_id]


DIRECTORY = Directory(
    Meeting(FIRST, OWNER, TWIN, EARLY),
    Meeting(SECOND, OWNER, TWIN, LATE),
    Meeting("rival-review", "rival_owner", TWIN, EARLY),
)


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        seed(harness, FIRST, EARLY)
        seed(harness, SECOND, LATE)
        yield harness
    finally:
        await harness.aclose()


async def queued_lineage(queue: JobQueue) -> list[dict[str, object]]:
    return [job.args for job in await queue.jobs_for(LINEAGE_TASK)]


async def test_the_trigger_refuses_while_classification_is_disabled(api: MemoryHarness) -> None:
    response = await api.post(f"/v1/decisions/lineage/{SECOND}/suggest")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "decision_lineage.disabled"
    assert await queued_lineage(api.jobs) == []


async def test_an_unknown_meeting_is_not_found_before_the_flag_is_checked(
    api: MemoryHarness,
) -> None:
    response = await api.post("/v1/decisions/lineage/rival-review/suggest")

    assert response.status_code == 404


async def test_the_trigger_queues_one_job_when_enabled(api: MemoryHarness) -> None:
    api.settings.lineage.enabled = True

    response = await api.post(f"/v1/decisions/lineage/{SECOND}/suggest")

    assert response.status_code == 202, response.text
    body = response.json()
    assert (body["meeting_id"], body["status"]) == (SECOND, "queued")
    assert await queued_lineage(api.jobs) == [{"meeting_id": SECOND}]


def debrief_worker(settings: Settings, *, cached: bool) -> tuple[DebriefWorker, JobQueue]:
    async def handler(job: DebriefJob, *, deps: DebriefDeps) -> DebriefOutcome:
        del deps
        return DebriefOutcome(
            meeting_id=SessionId(job.meeting_id),
            cached=cached,
            json_path=Path("debrief.json"),
            markdown_path=Path("debrief.md"),
        )

    queue = build_job_queue(InMemoryConnector())
    worker = DebriefWorker(
        DebriefDeps(
            settings=settings,
            transport=cast(StreamTransport, StreamDouble()),
            store=cast(SnapshotStore, EmptyStore()),
            shutdown=asyncio.Event(),
            handler=handler,
        ),
        queue,
    )
    return worker, queue


@pytest.mark.parametrize(
    ("enabled", "cached", "queued"),
    [(False, False, []), (True, True, []), (True, False, [{"meeting_id": "m1"}])],
)
async def test_a_fresh_debrief_queues_lineage_only_when_enabled(
    settings: Settings, *, enabled: bool, cached: bool, queued: list[dict[str, object]]
) -> None:
    settings.lineage.enabled = enabled
    worker, queue = debrief_worker(settings, cached=cached)
    await queue.defer_debrief(meeting_id="m1", force=True)

    await worker.run_once()

    assert await queued_lineage(queue) == queued


async def test_a_failed_lineage_enqueue_never_fails_the_debrief(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings.lineage.enabled = True
    worker, queue = debrief_worker(settings, cached=False)

    async def refuse(**_kwargs: object) -> int:
        raise ConnectionError

    monkeypatch.setattr(queue, "defer_lineage", refuse)
    job_id = await queue.defer_debrief(meeting_id="m1", force=True)

    await worker.run_once()

    fetched = await queue.fetch(job_id)
    assert fetched is not None
    assert fetched.status == "succeeded"


def lineage_worker(api: MemoryHarness, built: list[Settings]) -> tuple[LineageWorker, JobQueue]:
    def approvals(settings: Settings) -> ApprovalModel:
        built.append(settings)
        return ScriptedApproval()

    def ports(settings: Settings) -> LineagePorts:
        built.append(settings)
        return LineagePorts(
            ScriptedModel(postgres_versus_mysql("potential_contradiction")),
            HashEmbedder(),
            IDENTITY,
            settings.lineage.max_calls_per_meeting,
        )

    queue = build_job_queue(InMemoryConnector())
    worker = LineageWorker(
        LineageDeps(
            settings=api.settings,
            store=cast(MeetingDirectory, DIRECTORY),
            shutdown=asyncio.Event(),
            ports=ports,
            approvals=approvals,
        ),
        queue,
    )
    return worker, queue


async def test_the_worker_makes_no_model_call_while_disabled(api: MemoryHarness) -> None:
    built: list[Settings] = []
    worker, queue = lineage_worker(api, built)
    job_id = await queue.defer_lineage(meeting_id=SECOND)

    await worker.run_once()

    fetched = await queue.fetch(job_id)
    assert fetched is not None
    assert fetched.status == "succeeded"
    assert built == []
    assert read_suggestions(SCOPES[1], paths(api)(SECOND)).availability == "missing"


async def test_the_worker_writes_suggestions_for_the_owners_meetings_when_enabled(
    api: MemoryHarness,
) -> None:
    api.settings.lineage.enabled = True
    built: list[Settings] = []
    worker, queue = lineage_worker(api, built)
    job_id = await queue.defer_lineage(meeting_id=SECOND)

    await worker.run_once()

    fetched = await queue.fetch(job_id)
    document = read_suggestions(SCOPES[1], paths(api)(SECOND)).document
    assert fetched is not None
    assert fetched.status == "succeeded"
    assert len(built) == 1
    assert document is not None
    assert [item.relationship for item in document.suggestions] == ["potential_contradiction"]


@pytest.mark.parametrize(
    ("enabled", "status", "code"),
    [(False, 409, "decision_lineage.disabled"), (True, 202, None)],
)
async def test_the_approval_backfill_trigger_queues_only_when_enabled(
    api: MemoryHarness, *, enabled: bool, status: int, code: str | None
) -> None:
    api.settings.lineage.enabled = enabled

    response = await api.post(f"/v1/decisions/lineage/{FIRST}/approval-flags")

    assert response.status_code == status, response.text
    assert response.json().get("error", {}).get("code") == code
    queued = [job.args for job in await api.jobs.jobs_for(APPROVAL_BACKFILL_TASK)]
    assert queued == ([{"meeting_id": FIRST}] if enabled else [])


async def test_the_approval_backfill_trigger_hides_foreign_meetings(api: MemoryHarness) -> None:
    api.settings.lineage.enabled = True

    response = await api.post("/v1/decisions/lineage/rival-review/approval-flags")

    assert response.status_code == 404


@pytest.mark.parametrize("enabled", [False, True])
async def test_the_worker_backfills_approval_flags_only_when_enabled(
    api: MemoryHarness, *, enabled: bool
) -> None:
    api.settings.lineage.enabled = enabled
    built: list[Settings] = []
    worker, queue = lineage_worker(api, built)
    job_id = await queue.defer_approval_backfill(meeting_id=FIRST)

    await worker.run_once()

    fetched = await queue.fetch(job_id)
    report = read_debrief(paths(api)(FIRST))
    assert fetched is not None
    assert fetched.status == "succeeded"
    assert len(built) == int(enabled)
    assert all((item.approval_claim is not None) is enabled for item in report.items)


async def test_a_meeting_without_a_session_finishes_without_retrying(api: MemoryHarness) -> None:
    api.settings.lineage.enabled = True
    built: list[Settings] = []
    worker, queue = lineage_worker(api, built)
    job_id = await queue.defer_lineage(meeting_id="orphan-record")

    await worker.run_once()

    fetched = await queue.fetch(job_id)
    assert fetched is not None
    assert fetched.status == "succeeded"
    assert built == []
