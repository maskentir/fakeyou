from collections import Counter
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from statistics import median, quantiles
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict

from fakeyou.api.auth import Principal, require_owner
from fakeyou.api.status import session_status
from fakeyou.db.session_status import JoinRecord, SessionStatusRepository
from fakeyou.foundation.taxonomy import TERMINAL_PHASES

WITHDRAWN_REASONS = frozenset({"stopped_by_owner", "left_by_owner"})
UNKNOWN_REASON = "unknown"
PERCENTILE_CUTS = 20
P95_INDEX = 18


class Percentiles(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    count: int
    p50_seconds: float
    p95_seconds: float

    @classmethod
    def of(cls, seconds: Sequence[float]) -> "Percentiles | None":
        if not seconds:
            return None
        if len(seconds) == 1:
            return cls(count=1, p50_seconds=seconds[0], p95_seconds=seconds[0])
        cuts = quantiles(seconds, n=PERCENTILE_CUTS, method="inclusive")
        return cls(count=len(seconds), p50_seconds=median(seconds), p95_seconds=cuts[P95_INDEX])


class JoinReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    days: int
    attempts: int
    admitted: int
    waiting: int
    withdrawn: int
    not_admitted: dict[str, int]
    admission_rate: float | None
    time_to_admission: Percentiles | None
    lateness_after_scheduled_start: Percentiles | None


def join_report(records: Sequence[JoinRecord], days: int) -> JoinReport:
    unfinished = [record for record in records if record.admitted_at is None]
    ended = [record for record in unfinished if record.phase in TERMINAL_PHASES]
    withdrawn = [record for record in ended if record.terminal_reason in WITHDRAWN_REASONS]
    failed = Counter(
        record.terminal_reason or UNKNOWN_REASON
        for record in ended
        if record.terminal_reason not in WITHDRAWN_REASONS
    )
    admission = [
        (record.admitted_at - record.join_requested_at).total_seconds()
        for record in records
        if record.admitted_at is not None
    ]
    lateness = [
        (record.admitted_at - record.scheduled_at).total_seconds()
        for record in records
        if record.admitted_at is not None and record.scheduled_at is not None
    ]
    decided = len(admission) + sum(failed.values())
    return JoinReport(
        days=days,
        attempts=len(records),
        admitted=len(admission),
        waiting=len(unfinished) - len(ended),
        withdrawn=len(withdrawn),
        not_admitted=dict(sorted(failed.items())),
        admission_rate=round(len(admission) / decided, 4) if decided else None,
        time_to_admission=Percentiles.of(admission),
        lateness_after_scheduled_start=Percentiles.of(lateness),
    )


router = APIRouter(prefix="/v1/reliability", tags=["reliability"])


@router.get("/joins", response_model=JoinReport)
async def read_join_reliability(
    principal: Annotated[Principal, Depends(require_owner)],
    repository: Annotated[SessionStatusRepository, Depends(session_status)],
    days: Annotated[int, Query(ge=1, le=90)] = 7,
) -> JoinReport:
    since = datetime.now(UTC) - timedelta(days=days)
    return join_report(await repository.join_records(principal.owner_id, since), days)
