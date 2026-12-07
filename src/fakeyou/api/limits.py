from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, cast

from fastapi import Depends, Request

from fakeyou.api.auth import OwnerContext, Principal, owner_context
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import LimitSettings, Settings
from fakeyou.db.accounts import UsageKind

USAGE_LABELS: dict[UsageKind, str] = {
    "meeting": "meetings",
    "debrief": "debriefs",
    "answer": "decision answers",
    "lineage": "lineage runs",
    "ingestion": "memory ingestions",
    "reembed": "re-embeddings",
}


def daily_limit(limits: LimitSettings, kind: UsageKind) -> int:
    per_day: dict[UsageKind, int] = {
        "meeting": limits.meetings_per_day,
        "debrief": limits.debriefs_per_day,
        "answer": limits.answers_per_day,
        "lineage": limits.lineage_runs_per_day,
        "ingestion": limits.ingestions_per_day,
        "reembed": limits.reembeds_per_day,
    }
    return per_day[kind]


@dataclass(frozen=True, slots=True)
class Allowance:
    owner: OwnerContext
    limits: LimitSettings

    @property
    def principal(self) -> Principal:
        return self.owner.principal

    async def spend(self, kind: UsageKind) -> None:
        if self.principal.is_admin:
            return
        limit = daily_limit(self.limits, kind)
        today = datetime.now(UTC).date()
        spent = await self.owner.accounts.spend_allowance(
            self.principal.owner_id, kind, today, limit
        )
        if not spent:
            label = f"{limit} {USAGE_LABELS[kind]} per day"
            raise FakeYouError(ErrorCode.ACCOUNT_LIMIT_REACHED, limit=label)

    def require_below(self, count: int, limit: int, what: str) -> None:
        if not self.principal.is_admin and count >= limit:
            raise FakeYouError(ErrorCode.ACCOUNT_LIMIT_REACHED, limit=f"{limit} {what}")

    def require_within(self, amount: float, limit: float, what: str) -> None:
        if not self.principal.is_admin and amount > limit:
            raise FakeYouError(ErrorCode.ACCOUNT_LIMIT_REACHED, limit=f"{limit:g} {what}")


async def allowance(
    request: Request, owner: Annotated[OwnerContext, Depends(owner_context)]
) -> Allowance:
    return Allowance(owner, cast(Settings, request.app.state.settings).limits)


Spender = Annotated[Allowance, Depends(allowance)]
