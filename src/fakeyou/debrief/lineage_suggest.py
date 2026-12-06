import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal, Protocol

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.debrief.debrief import SERVABLE_DEBRIEF
from fakeyou.debrief.lineage import comparison_window
from fakeyou.debrief.lineage_classifier import (
    AbstainReason,
    ClassifierRequest,
    ValidatorVersion,
    prepare_call,
    validate_output,
)
from fakeyou.debrief.lineage_retrieval import EmbeddingIndex, retrieval_text, text_digest
from fakeyou.debrief.lineage_suggestions import (
    ClassifierIdentity,
    LineageSuggestions,
    Suggestion,
    publish_suggestions,
    read_suggestions,
    suggestion_for,
    suggestion_state,
)
from fakeyou.debrief.register import (
    DecisionRecord,
    DecisionRegister,
    MeetingScope,
    RegisterQuery,
    build_register,
)
from fakeyou.persistence.ingestion_status import record_lock

VALIDATOR: ValidatorVersion = "v3"
SuggestStop = Literal["call_cap"]


class LineageModel(Protocol):
    async def classify(self, request: ClassifierRequest) -> str: ...


class TextEmbedder(Protocol):
    async def embed(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...


@dataclass(frozen=True, slots=True)
class LineagePorts:
    model: LineageModel
    embedder: TextEmbedder
    classifier: ClassifierIdentity
    max_calls: int


@dataclass(frozen=True, slots=True)
class SuggestOutcome:
    meeting_id: str
    calls: int
    suggestions: int
    kept_reviews: int
    dropped: int
    abstained: dict[AbstainReason, int]
    unrelated: int
    stopped: SuggestStop | None
    revision: str


@dataclass(frozen=True, slots=True)
class _Classified:
    suggestions: tuple[Suggestion, ...]
    abstained: Counter[AbstainReason]
    unrelated: int
    calls: int
    stopped: SuggestStop | None


def _unit(vector: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(math.fsum(value * value for value in vector))
    if norm == 0:
        raise ValueError("the embedder returned a zero vector")
    return tuple(value / norm for value in vector)


async def _index(
    embedder: TextEmbedder, later: Sequence[DecisionRecord], register: DecisionRegister
) -> EmbeddingIndex:
    window = comparison_window(later[0].scope, register)
    texts = sorted(
        {retrieval_text(record) for record in later}
        | {retrieval_text(record) for record in register.records if record.record_id in window}
    )
    vectors = await embedder.embed(texts)
    if len(vectors) != len(texts):
        raise ValueError("the embedder returned a different number of vectors")
    return EmbeddingIndex(
        {text_digest(text): _unit(vector) for text, vector in zip(texts, vectors, strict=True)}
    )


async def _classify(
    scope: MeetingScope, register: DecisionRegister, ports: LineagePorts
) -> _Classified:
    later = [record for record in register.records if record.scope.meeting_id == scope.meeting_id]
    abstained: Counter[AbstainReason] = Counter()
    suggestions: list[Suggestion] = []
    if not later or not comparison_window(scope, register):
        return _Classified((), abstained, 0, 0, None)
    index = await _index(ports.embedder, later, register)
    calls = unrelated = 0
    for record in later:
        call = prepare_call(record, register, index)
        if call is None:
            continue
        if calls >= ports.max_calls:
            return _Classified(tuple(suggestions), abstained, unrelated, calls, "call_cap")
        calls += 1
        raw = await ports.model.classify(call.request)
        for ref, decision in validate_output(call, raw, VALIDATOR).items():
            if decision.reason is not None:
                abstained[decision.reason] += 1
                continue
            if decision.label == "no_established_relationship":
                unrelated += 1
                continue
            if decision.label == "abstain":
                continue
            suggestions.append(
                suggestion_for(
                    scope,
                    call.record_for(ref),
                    record,
                    decision.label,
                    (decision.evidence.first, decision.evidence.second),
                )
            )
    return _Classified(tuple(suggestions), abstained, unrelated, calls, None)


def _publish(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    scope: MeetingScope,
    classified: _Classified,
    document: LineageSuggestions,
) -> SuggestOutcome:
    record_path = record_path_for(scope.meeting_id)
    with record_lock(record_path, purpose="lineage"):
        register = build_register(scopes, record_path_for, RegisterQuery())
        records = {record.record_id: record for record in register.records}
        current = read_suggestions(scope, record_path).document
        reviewed = (
            ()
            if current is None
            else tuple(
                item
                for item in current.suggestions
                if item.review.state != "pending"
                and suggestion_state(current, item, records) == "current"
            )
        )
        taken = {(item.earlier_record_id, item.later_record_id) for item in reviewed}
        fresh = tuple(
            item
            for item in classified.suggestions
            if (item.earlier_record_id, item.later_record_id) not in taken
            and suggestion_state(document, item, records) == "current"
        )
        dropped = len(classified.suggestions) - len(fresh)
        published = document.model_copy(update={"suggestions": reviewed + fresh})
        revision = publish_suggestions(record_path, LineageSuggestions.model_validate(published))
    return SuggestOutcome(
        meeting_id=scope.meeting_id,
        calls=classified.calls,
        suggestions=len(fresh),
        kept_reviews=len(reviewed),
        dropped=dropped,
        abstained=dict(classified.abstained),
        unrelated=classified.unrelated,
        stopped=classified.stopped,
        revision=revision,
    )


async def suggest_lineage(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    meeting_id: str,
    ports: LineagePorts,
    *,
    generated_at: datetime,
) -> SuggestOutcome:
    scope = next((item for item in scopes if item.meeting_id == meeting_id), None)
    if scope is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    register = build_register(scopes, record_path_for, RegisterQuery())
    coverage = next(item for item in register.meetings if item.scope.meeting_id == meeting_id)
    if coverage.debrief not in SERVABLE_DEBRIEF:
        raise FakeYouError(ErrorCode.INPUT_INVALID, reason="lineage_source_unavailable")
    classified = await _classify(scope, register, ports)
    document = LineageSuggestions.model_construct(
        schema_version="decision_lineage_suggestions/v1",
        owner_id=scope.owner_id,
        twin_id=scope.twin_id,
        meeting_id=scope.meeting_id,
        generated_at=generated_at,
        classifier=ports.classifier,
        suggestions=classified.suggestions,
        abstained=dict(classified.abstained),
        unrelated=classified.unrelated,
    )
    return _publish(scopes, record_path_for, scope, classified, document)
