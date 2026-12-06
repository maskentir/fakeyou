import asyncio
import logging
from collections.abc import Callable, Coroutine, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, cast

from procrastinate import RetryStrategy
from procrastinate.job_context import JobContext
from procrastinate.worker import Worker

from fakeyou.config.identifiers import is_identifier, parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import APPROVAL_BACKFILL_TASK, LINEAGE_QUEUE, LINEAGE_TASK, JobQueue
from fakeyou.debrief.approval_backfill import (
    ApprovalBackfill,
    ApprovalModel,
    backfill_approval_flags,
)
from fakeyou.debrief.lineage_suggest import LineagePorts, SuggestOutcome, suggest_lineage
from fakeyou.debrief.register import MeetingScope
from fakeyou.orchestration.lineage_models import approval_model, lineage_ports
from fakeyou.persistence.record import meeting_record_path

logger = logging.getLogger(__name__)

LINEAGE_DELIVERY_LIMIT = 3


class MeetingSnapshot(Protocol):
    @property
    def meeting_id(self) -> str: ...

    @property
    def owner_id(self) -> str: ...

    @property
    def twin_id(self) -> str: ...

    @property
    def created_at(self) -> str: ...


class MeetingDirectory(Protocol):
    async def load(self, meeting_id: str) -> MeetingSnapshot | None: ...

    async def list_for(self, owner_id: str) -> Sequence[MeetingSnapshot]: ...


@dataclass(frozen=True, slots=True)
class LineageDeps:
    settings: Settings
    store: MeetingDirectory
    shutdown: asyncio.Event
    ports: Callable[[Settings], LineagePorts] = lineage_ports
    approvals: Callable[[Settings], ApprovalModel] = approval_model
    now: Callable[[], datetime] = lambda: datetime.now(UTC)


async def owner_scopes(store: MeetingDirectory, meeting_id: str) -> list[MeetingScope]:
    snapshot = await store.load(meeting_id)
    if snapshot is None:
        return []
    return [
        MeetingScope(item.owner_id, item.twin_id, item.meeting_id, item.created_at)
        for item in await store.list_for(snapshot.owner_id)
        if item.owner_id == snapshot.owner_id
    ]


async def run_lineage_job(deps: LineageDeps, meeting_id: str) -> SuggestOutcome | None:
    settings = deps.settings
    if not settings.lineage.enabled:
        logger.info("lineage suggestion for %s skipped: classification is disabled", meeting_id)
        return None
    scopes = await owner_scopes(deps.store, meeting_id)
    if not scopes:
        logger.warning("lineage suggestion for %s skipped: the meeting has no session", meeting_id)
        return None
    root = settings.paths.record_dir
    return await suggest_lineage(
        scopes,
        lambda meeting: meeting_record_path(root, parse_session_id(meeting, field="meeting_id")),
        meeting_id,
        deps.ports(settings),
        generated_at=deps.now(),
    )


async def run_backfill_job(deps: LineageDeps, meeting_id: str) -> ApprovalBackfill | None:
    settings = deps.settings
    if not settings.lineage.enabled:
        logger.info("approval backfill for %s skipped: classification is disabled", meeting_id)
        return None
    record_path = meeting_record_path(
        settings.paths.record_dir, parse_session_id(meeting_id, field="meeting_id")
    )
    return await backfill_approval_flags(record_path, deps.approvals(settings))


class LineageWorker:
    def __init__(self, deps: LineageDeps, queue: JobQueue) -> None:
        self._deps = deps
        self._queue = queue
        queue.task(
            pass_context=True,
            name=LINEAGE_TASK,
            queue=LINEAGE_QUEUE,
            retry=RetryStrategy(
                max_attempts=LINEAGE_DELIVERY_LIMIT - 1, wait=30, exponential_wait=2
            ),
        )(self._suggest)
        queue.task(
            pass_context=True,
            name=APPROVAL_BACKFILL_TASK,
            queue=LINEAGE_QUEUE,
            retry=RetryStrategy(
                max_attempts=LINEAGE_DELIVERY_LIMIT - 1, wait=30, exponential_wait=2
            ),
        )(self._backfill)

    async def run_forever(self) -> None:
        await self._queue.open()
        worker = Worker(app=self._queue.app, queues=[LINEAGE_QUEUE], install_signal_handlers=False)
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
            queues=[LINEAGE_QUEUE], wait=False, install_signal_handlers=False
        )

    async def _suggest(self, context: JobContext, meeting_id: str) -> str | None:
        if not is_identifier(meeting_id):
            logger.warning("lineage job without a readable meeting")
            return None
        try:
            outcome = await run_lineage_job(self._deps, meeting_id)
        except Exception as error:
            logger.warning(
                "lineage job for %s failed on attempt %d: %s",
                meeting_id,
                context.job.attempts + 1,
                type(error).__name__,
            )
            raise
        if outcome is None:
            return None
        logger.info(
            "lineage job for %s: %d calls, %d suggestions, stopped=%s",
            meeting_id,
            outcome.calls,
            outcome.suggestions,
            outcome.stopped,
        )
        return outcome.revision

    async def _backfill(self, context: JobContext, meeting_id: str) -> str | None:
        if not is_identifier(meeting_id):
            logger.warning("approval backfill job without a readable meeting")
            return None
        try:
            outcome = await run_backfill_job(self._deps, meeting_id)
        except Exception as error:
            logger.warning(
                "approval backfill for %s failed on attempt %d: %s",
                meeting_id,
                context.job.attempts + 1,
                type(error).__name__,
            )
            raise
        if outcome is None:
            return None
        logger.info(
            "approval backfill for %s: %s, %d assessed, %d flagged",
            meeting_id,
            outcome.status,
            outcome.assessed,
            outcome.flagged,
        )
        return outcome.status
