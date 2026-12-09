import asyncio
import logging
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from typing import Protocol, cast

from procrastinate import RetryStrategy
from procrastinate.job_context import JobContext
from procrastinate.worker import Worker

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import is_identifier, parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import DEBRIEF_QUEUE, DEBRIEF_TASK, JobQueue
from fakeyou.debrief.debrief import DebriefModels
from fakeyou.debrief.debrief_service import (
    DebriefOutcome,
    DebriefRequest,
    DebriefWiring,
    run_debrief,
)
from fakeyou.memory.persona import PersonaProfile
from fakeyou.observability.faults import capture_error
from fakeyou.observability.journal import Journal, journal_path
from fakeyou.orchestration.assembly import stop_signal_handlers
from fakeyou.orchestration.providers import create_debrief_chat_model, create_fallback_chat_model
from fakeyou.persistence.ingestion_status import read_status
from fakeyou.persistence.layout import MeetingDir
from fakeyou.persistence.retention import purge_records_expired
from fakeyou.persistence.segments import ObjectStore, SegmentFile, push_appended_segments
from fakeyou.transport.streams import StreamTransport
from fakeyou.worker.consumer import SnapshotStore
from fakeyou.worker.keys import meeting_job_settings

logger = logging.getLogger(__name__)

DEBRIEF_DELIVERY_LIMIT = 5
RECORD_PURGE_TASK = "purge_expired_records"
RECORD_PURGE_CRON = "17 3 * * *"
DEBRIEF_INGESTION_WAIT_SECONDS = 180.0
DEBRIEF_INGESTION_POLL_SECONDS = 2.0
INVALID_JOB_DETAIL = "debrief_job_invalid"
FAILED_JOB_DETAIL = "debrief_job_failed"
DEAD_LETTER_DETAIL = "debrief_job_dead_lettered"
_FAULT_SOURCE = "debrief"


@dataclass(frozen=True, slots=True)
class DebriefJob:
    meeting_id: str
    force: bool


class DebriefHandler(Protocol):
    async def __call__(
        self,
        job: DebriefJob,
        *,
        deps: "DebriefDeps",
    ) -> DebriefOutcome: ...


@dataclass(frozen=True, slots=True)
class DebriefDeps:
    settings: Settings
    transport: StreamTransport
    store: SnapshotStore
    shutdown: asyncio.Event
    handler: DebriefHandler | None = None
    journal: Journal | None = None
    objects: ObjectStore | None = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _error_fields(error: Exception) -> dict[str, str]:
    fields = {"error_type": type(error).__name__}
    code = getattr(error, "code", None)
    if code is not None:
        fields["error_code"] = str(code.value if hasattr(code, "value") else code)
    return fields


def debrief_models(settings: Settings) -> DebriefModels:
    return DebriefModels(create_debrief_chat_model(settings), create_fallback_chat_model(settings))


async def _operator(store: SnapshotStore, meeting_id: str) -> PersonaProfile:
    snapshot = await store.load(meeting_id)
    if snapshot is None:
        raise FakeYouError(ErrorCode.MEMORY_PERSONA_UNREADABLE, reason=meeting_id)
    if snapshot.persona is not None:
        return snapshot.persona
    return PersonaProfile.model_validate(
        {
            "owner_id": snapshot.owner_id,
            "twin_id": snapshot.twin_id,
            "display_name": snapshot.twin_name or snapshot.twin_id,
            "role": "meeting participant",
        }
    )


async def build_debrief_request(deps: DebriefDeps, job: DebriefJob) -> DebriefRequest:
    settings = await meeting_job_settings(deps.transport, deps.store, deps.settings, job.meeting_id)
    return DebriefRequest(
        meeting_id=parse_session_id(job.meeting_id, field="meeting_id"),
        operator=await _operator(deps.store, job.meeting_id),
        settings=settings,
        force=job.force,
    )


async def run_debrief_job(job: DebriefJob, *, deps: DebriefDeps) -> DebriefOutcome:
    request = await build_debrief_request(deps, job)
    return await run_debrief(
        request,
        DebriefWiring(
            models=partial(debrief_models, request.settings),
            stop_signals=stop_signal_handlers,
        ),
    )


class DebriefWorker:
    def __init__(self, deps: DebriefDeps, queue: JobQueue) -> None:
        self._deps = deps
        self._handler = deps.handler or run_debrief_job
        self._transport = deps.transport
        self._queue = queue
        queue.task(
            pass_context=True,
            name=DEBRIEF_TASK,
            queue=DEBRIEF_QUEUE,
            retry=RetryStrategy(
                max_attempts=DEBRIEF_DELIVERY_LIMIT - 1, wait=5, exponential_wait=2
            ),
        )(self._debrief_meeting)
        purge = queue.task(name=RECORD_PURGE_TASK, queue=DEBRIEF_QUEUE)(self.purge_expired_records)
        queue.periodic(purge, cron=RECORD_PURGE_CRON, periodic_id=RECORD_PURGE_TASK)

    async def purge_expired_records(self, timestamp: int) -> int:
        del timestamp
        report = await asyncio.to_thread(
            purge_records_expired, root=None, days=None, settings=self._deps.settings
        )
        logger.info("record retention expired %d transcripts", len(report.removed))
        return len(report.removed)

    async def run_forever(self) -> None:
        await self._queue.open()
        worker = Worker(app=self._queue.app, queues=[DEBRIEF_QUEUE], install_signal_handlers=False)
        run = cast(Callable[[], Coroutine[object, object, None]], worker.run)
        stop = cast(Callable[[], None], worker.stop)
        running = asyncio.create_task(run())
        try:
            await self._deps.shutdown.wait()
        finally:
            stop()
            await running
            await self._queue.close()

    async def run_once(self) -> None:
        await self._queue.open()
        await self._queue.app.run_worker_async(
            queues=[DEBRIEF_QUEUE], wait=False, install_signal_handlers=False
        )

    async def _debrief_meeting(
        self, context: JobContext, meeting_id: str, *, force: bool
    ) -> DebriefOutcome | None:
        if not is_identifier(meeting_id):
            await self._fault(meeting_id, INVALID_JOB_DETAIL)
            return None
        job = DebriefJob(meeting_id=meeting_id, force=force)
        try:
            await self._await_ingestion(job.meeting_id)
            outcome = await self._handler(job, deps=self._deps)
        except Exception as error:
            attempts = context.job.attempts
            detail = (
                DEAD_LETTER_DETAIL if attempts + 1 >= DEBRIEF_DELIVERY_LIMIT else FAILED_JOB_DETAIL
            )
            await self._fault(meeting_id, detail, **_error_fields(error))
            raise
        finally:
            await self._push_journal_segments(meeting_id)
        logger.info("debrief job for %s finished", job.meeting_id)
        if self._deps.settings.lineage.enabled and not outcome.cached:
            await self._queue_lineage(job.meeting_id)
        return outcome

    async def _queue_lineage(self, meeting_id: str) -> None:
        _queued, error = await capture_error(
            partial(self._queue.defer_lineage, meeting_id=meeting_id)
        )
        if error is not None:
            logger.warning("queueing lineage for meeting %s failed: %s", meeting_id, error)

    async def _await_ingestion(self, meeting_id: str) -> None:
        deadline = time.monotonic() + DEBRIEF_INGESTION_WAIT_SECONDS
        path = MeetingDir(
            self._deps.settings.paths.record_dir,
            parse_session_id(meeting_id, field="meeting_id"),
        ).ingestion
        while time.monotonic() < deadline:
            status = read_status(path)
            if status is None or status.status in ("completed", "interrupted", "failed"):
                return
            await asyncio.sleep(DEBRIEF_INGESTION_POLL_SECONDS)

    async def _push_journal_segments(self, meeting_id: str) -> None:
        objects = self._deps.objects
        if objects is None:
            return
        files = (
            SegmentFile(
                "journal",
                journal_path(
                    self._deps.settings.paths.journal_dir,
                    parse_session_id(meeting_id, field="meeting_id"),
                ),
            ),
        )
        _pushed, error = await capture_error(
            partial(push_appended_segments, objects, meeting_id, files)
        )
        if error is not None:
            logger.warning("pushing journal segments for meeting %s failed: %s", meeting_id, error)

    async def _fault(self, meeting_id: str, detail: str, **extra: str) -> None:
        if not is_identifier(meeting_id):
            logger.warning("debrief entry without a readable meeting: %s", detail)
            return
        await self._transport.publish_event(
            meeting_id,
            {
                "v": "1",
                "type": "fault",
                "at": _now_iso(),
                "meeting_id": meeting_id,
                "source": _FAULT_SOURCE,
                "detail": detail,
                **extra,
            },
        )
