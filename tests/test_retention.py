from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from procrastinate.testing import InMemoryConnector

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import build_job_queue
from fakeyou.debrief.debrief import debrief_report_status
from fakeyou.persistence.layout import MeetingDir
from fakeyou.persistence.record_expiry import read_record_expiry
from fakeyou.persistence.retention import (
    PurgeReport,
    purge_audio_expired,
    purge_records_expired,
    purge_voiceprints_expired,
)
from fakeyou.transport.streams import StreamTransport
from fakeyou.worker.consumer import SnapshotStore
from fakeyou.worker.debrief import (
    RECORD_PURGE_CRON,
    RECORD_PURGE_TASK,
    DebriefDeps,
    DebriefWorker,
)
from tests._error_support import message_pattern
from tests._persistence_fakes import RecordingJournal
from tests._voiceprint_fakes import InMemoryVoiceprints
from tests._voiceprint_support import stored_record
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, SECOND
from tests.test_lineage import record_ids, seed_two
from tests.test_lineage_suggest import paths
from tests.test_worker_job_consumers import EmptyStore, StreamDouble

DAY = 86400.0


def aged_directory(directory: Path, age_days: float, payload: bytes) -> None:
    directory.mkdir(parents=True)
    (directory / "slot-0.wav").write_bytes(payload)
    stamp = time.time() - age_days * DAY
    for path in [*directory.rglob("*"), directory]:
        os.utime(path, (stamp, stamp))


def test_audio_purge_returns_removed_meetings_and_kept_count(
    settings: Settings, tmp_path: Path
) -> None:
    root = tmp_path / "meetings"
    aged_directory(root / "meeting-old" / "audio", 40.0, b"\x00\x01" * 80)
    aged_directory(root / "meeting-new" / "audio", 1.0, b"\x00\x01" * 80)

    report = purge_audio_expired(root=root, days=None, settings=settings)

    assert isinstance(report, PurgeReport)
    assert report.removed == ["meeting-old"]
    assert report.kept == 1
    assert report.freed_bytes == 160
    assert not (root / "meeting-old" / "audio").exists()
    assert (root / "meeting-new" / "audio").exists()


def test_audio_purge_rejects_non_positive_days(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(FakeYouError, match="positive") as rejected:
        purge_audio_expired(root=tmp_path, days=0, settings=settings)

    assert rejected.value.code is ErrorCode.AUDIO_RETENTION_DAYS_NOT_POSITIVE


def test_voiceprint_purge_returns_removed_ids_and_journals_each(settings: Settings) -> None:
    store = InMemoryVoiceprints()
    store.save(stored_record("alice", (1.0, 0.0), last_used_at=datetime(2026, 1, 1, tzinfo=UTC)))
    store.save(stored_record("bob", (0.0, 1.0), last_used_at=datetime.now(UTC)))
    journal = RecordingJournal()

    removed = purge_voiceprints_expired(settings=settings, store=store, journal=journal)

    assert removed == ["alice"]
    assert [row["person_id"] for row in journal.events("voiceprint_expired")] == ["alice"]
    assert [record.person_id for record in store.load_all()] == ["bob"]


def test_voiceprint_purge_without_store_requires_database_url(settings: Settings) -> None:
    settings.database.url = None

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.DATABASE_URL_MISSING)):
        purge_voiceprints_expired(settings=settings)


def aged_record(record: Path, age_days: float) -> None:
    stamp = time.time() - age_days * DAY
    os.utime(record, (stamp, stamp))


@pytest.fixture
async def decisions(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_an_expired_transcript_is_deleted_and_its_decisions_stay_served(
    decisions: MemoryHarness,
) -> None:
    ids = await seed_two(decisions)
    first, second = record_path(decisions, FIRST), record_path(decisions, SECOND)
    digest = hashlib.sha256(first.read_bytes()).hexdigest()
    aged_record(first, 91)

    report = purge_records_expired(root=None, days=None, settings=decisions.settings)

    expiry = read_record_expiry(first)
    assert (report.removed, report.kept) == ([FIRST], 1)
    assert not first.exists()
    assert second.exists()
    assert expiry is not None
    assert (expiry.record_sha256, expiry.retention_days) == (digest, 90)
    assert debrief_report_status(first) == "source_expired"
    assert debrief_report_status(second) == "available"
    assert await record_ids(decisions) == ids


async def test_an_expiry_that_does_not_match_the_debrief_withdraws_it(
    decisions: MemoryHarness,
) -> None:
    ids = await seed_two(decisions)
    first = record_path(decisions, FIRST)
    aged_record(first, 91)
    purge_records_expired(root=None, days=None, settings=decisions.settings)
    tombstone = MeetingDir.from_record_path(first).record_expiry
    tombstone.write_text(
        tombstone.read_text(encoding="utf-8").replace(
            json.loads(tombstone.read_text(encoding="utf-8"))["record_sha256"], "0" * 64
        ),
        encoding="utf-8",
    )

    remaining = await record_ids(decisions)

    assert debrief_report_status(first) == "invalid"
    assert {key for key in remaining if key[0] == FIRST} == set()
    assert {key: value for key, value in ids.items() if key[0] == SECOND} == remaining


def test_record_purge_rejects_non_positive_days(settings: Settings, tmp_path: Path) -> None:
    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.RECORD_RETENTION_DAYS_NOT_POSITIVE)
    ):
        purge_records_expired(root=tmp_path, days=0, settings=settings)


def record_path(api: MemoryHarness, meeting_id: str) -> Path:
    return paths(api)(meeting_id)


async def test_the_debrief_worker_purges_expired_transcripts_daily(
    decisions: MemoryHarness,
) -> None:
    await seed_two(decisions)
    first = record_path(decisions, FIRST)
    aged_record(first, 91)
    queue = build_job_queue(InMemoryConnector())
    deps = DebriefDeps(
        settings=decisions.settings,
        transport=cast(StreamTransport, StreamDouble()),
        store=cast(SnapshotStore, EmptyStore()),
        shutdown=asyncio.Event(),
    )
    worker = DebriefWorker(deps, queue)
    DebriefWorker(deps, queue)

    removed = await worker.purge_expired_records(0)

    [scheduled] = queue.app.periodic_registry.periodic_tasks.values()
    assert (scheduled.task.name, scheduled.cron) == (RECORD_PURGE_TASK, RECORD_PURGE_CRON)
    assert removed == 1
    assert not first.exists()
