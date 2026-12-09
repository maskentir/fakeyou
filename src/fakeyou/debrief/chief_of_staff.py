from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.debrief.register import (
    DecisionRecord,
    MeetingCoverage,
    MeetingScope,
    RegisterQuery,
    build_register,
)
from fakeyou.persistence.action_lifecycle import LifecycleEntry, LifecycleState

UNRESOLVED_STATUSES = frozenset({"needs_owner", "uncertain"})


@dataclass(frozen=True, slots=True)
class BriefItem:
    record: DecisionRecord
    lifecycle_state: LifecycleState | None = None


@dataclass(frozen=True, slots=True)
class ChiefOfStaffBrief:
    twin_id: str
    meeting_id: str | None
    action_items: tuple[BriefItem, ...]
    decisions: tuple[BriefItem, ...]
    open_questions: tuple[BriefItem, ...]
    coverage: tuple[MeetingCoverage, ...]
    corrupt_meetings: tuple[str, ...] = ()


class _LifecycleLoader:
    def __init__(self, lifecycle_for: Callable[[str], Mapping[str, LifecycleEntry]]) -> None:
        self._for = lifecycle_for
        self._cache: dict[str, Mapping[str, LifecycleEntry]] = {}
        self.corrupt: list[str] = []

    def states_for(self, meeting_id: str) -> Mapping[str, LifecycleEntry]:
        if meeting_id not in self._cache:
            try:
                self._cache[meeting_id] = self._for(meeting_id)
            except FakeYouError as error:
                if error.code is not ErrorCode.DEBRIEF_ACTION_LIFECYCLE_CORRUPT:
                    raise
                self.corrupt.append(meeting_id)
                self._cache[meeting_id] = {}
        return self._cache[meeting_id]


def _partition(
    records: Sequence[DecisionRecord],
    *,
    meeting_id: str | None,
    states_for: Callable[[str], Mapping[str, LifecycleEntry]],
) -> tuple[tuple[BriefItem, ...], tuple[BriefItem, ...], tuple[BriefItem, ...]]:
    action_items: list[BriefItem] = []
    decisions: list[BriefItem] = []
    open_questions: list[BriefItem] = []
    for record in records:
        if meeting_id is not None and record.scope.meeting_id == meeting_id:
            continue
        if record.kind == "action_item":
            entry = states_for(record.scope.meeting_id).get(record.record_id)
            state = entry.state if entry is not None else "open"
            if state == "open":
                action_items.append(BriefItem(record, lifecycle_state=state))
        elif record.kind in ("decision_claim", "owner_decision"):
            if record.status in UNRESOLVED_STATUSES:
                decisions.append(BriefItem(record))
        elif record.kind == "open_question":
            if record.status in UNRESOLVED_STATUSES:
                open_questions.append(BriefItem(record))
    return tuple(action_items), tuple(decisions), tuple(open_questions)


def build_brief(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    *,
    twin_id: str,
    meeting_id: str | None,
    lifecycle_for: Callable[[str], Mapping[str, LifecycleEntry]],
) -> ChiefOfStaffBrief:
    register = build_register(scopes, record_path_for, RegisterQuery(twin_id=twin_id))
    loader = _LifecycleLoader(lifecycle_for)
    for coverage in register.meetings:
        loader.states_for(coverage.scope.meeting_id)
    action_items, decisions, open_questions = _partition(
        register.records, meeting_id=meeting_id, states_for=loader.states_for
    )
    return ChiefOfStaffBrief(
        twin_id=twin_id,
        meeting_id=meeting_id,
        action_items=tuple(action_items),
        decisions=tuple(decisions),
        open_questions=tuple(open_questions),
        coverage=register.meetings,
        corrupt_meetings=tuple(loader.corrupt),
    )
