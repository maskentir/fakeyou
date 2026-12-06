import hashlib
import json
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from openai import AsyncOpenAI

from fakeyou.catalog.errors import FakeYouError
from fakeyou.config.identifiers import parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.debrief.lineage_classifier import ClassifierRequest
from fakeyou.debrief.lineage_suggest import LineagePorts, SuggestOutcome, suggest_lineage
from fakeyou.debrief.lineage_suggestions import ClassifierIdentity, read_suggestions
from fakeyou.debrief.register import MeetingScope
from fakeyou.orchestration.lineage_models import OpenAITextEmbedder
from fakeyou.persistence.record import meeting_record_path
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, SECOND
from tests.test_lineage import EARLY, LATE, MYSQL, OWNER, POSTGRES, TWIN, lineage, seed

GENERATED = datetime(2026, 10, 11, tzinfo=UTC)
IDENTITY = ClassifierIdentity(
    provider="google",
    model="gemini-3.8-flash",
    prompt_version="lineage-classifier/v3",
    validator_version="v3",
    retrieval="embedding",
)
SCOPES = (
    MeetingScope(OWNER, TWIN, FIRST, EARLY),
    MeetingScope(OWNER, TWIN, SECOND, LATE),
)


class HashEmbedder:
    def __init__(self) -> None:
        self.calls: list[Sequence[str]] = []

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        self.calls.append(texts)
        return [
            [1.0 + byte / 255 for byte in hashlib.sha256(text.encode()).digest()[:8]]
            for text in texts
        ]


class ScriptedModel:
    def __init__(self, label_for: Callable[[str, str], str], *, raw: str | None = None) -> None:
        self._label_for = label_for
        self._raw = raw
        self.requests: list[ClassifierRequest] = []

    async def classify(self, request: ClassifierRequest) -> str:
        self.requests.append(request)
        if self._raw is not None:
            return self._raw
        comparisons = []
        for candidate in request.candidates:
            label = self._label_for(candidate.text, request.later.text)
            cited = label not in ("abstain", "no_established_relationship")
            comparisons.append(
                {
                    "candidate": candidate.ref,
                    "label": label,
                    "earlier_evidence": [candidate.quotes[0].entry_id] if cited else [],
                    "later_evidence": [request.later.quotes[0].entry_id] if cited else [],
                }
            )
        return json.dumps({"comparisons": comparisons})


def postgres_versus_mysql(label: str) -> Callable[[str, str], str]:
    def label_for(earlier: str, later: str) -> str:
        return label if (earlier, later) == (POSTGRES, MYSQL) else "no_established_relationship"

    return label_for


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        seed(harness, FIRST, EARLY)
        seed(harness, SECOND, LATE)
        yield harness
    finally:
        await harness.aclose()


def paths(api: MemoryHarness) -> Callable[[str], Path]:
    return lambda meeting: meeting_record_path(
        api.settings.paths.record_dir, parse_session_id(meeting, field="meeting_id")
    )


async def suggest(
    api: MemoryHarness, model: ScriptedModel, *, meeting_id: str = SECOND, max_calls: int = 50
) -> SuggestOutcome:
    ports = LineagePorts(model, HashEmbedder(), IDENTITY, max_calls)
    return await suggest_lineage(SCOPES, paths(api), meeting_id, ports, generated_at=GENERATED)


async def test_suggestions_are_written_for_the_later_meeting_and_served_pending(
    api: MemoryHarness,
) -> None:
    model = ScriptedModel(postgres_versus_mysql("potential_contradiction"))

    outcome = await suggest(api, model)
    document = read_suggestions(SCOPES[1], paths(api)(SECOND)).document

    assert document is not None
    assert outcome.calls == len(model.requests) > 0
    assert outcome.suggestions == 1
    assert outcome.unrelated == document.unrelated > 0
    assert outcome.stopped is None
    [suggestion] = document.suggestions
    assert (suggestion.relationship, suggestion.review.state) == (
        "potential_contradiction",
        "pending",
    )
    assert document.classifier == IDENTITY
    assert all(request.prompt_version == "lineage-classifier/v3" for request in model.requests)
    served = await lineage(api, suggestion.later_record_id)
    assert served["suggestion_accounting"]["pending"] == 1


async def test_a_supersession_on_unassessed_approval_flags_is_abstained(
    api: MemoryHarness,
) -> None:
    outcome = await suggest(api, ScriptedModel(postgres_versus_mysql("potential_supersession")))

    assert outcome.suggestions == 0
    assert outcome.abstained == {"approval_unassessed": 1}


async def test_unreadable_model_output_abstains_and_still_records_the_run(
    api: MemoryHarness,
) -> None:
    model = ScriptedModel(postgres_versus_mysql("related_discussion"), raw="")

    outcome = await suggest(api, model)

    assert outcome.suggestions == 0
    assert set(outcome.abstained) == {"invalid_output"}
    assert read_suggestions(SCOPES[1], paths(api)(SECOND)).availability == "available"


async def test_the_call_cap_stops_the_run_and_keeps_what_was_classified(
    api: MemoryHarness,
) -> None:
    model = ScriptedModel(postgres_versus_mysql("potential_contradiction"))

    outcome = await suggest(api, model, max_calls=1)

    assert (outcome.calls, outcome.stopped) == (1, "call_cap")
    assert len(model.requests) == 1


async def test_a_rerun_keeps_owner_reviews_and_replaces_pending_suggestions(
    api: MemoryHarness,
) -> None:
    first = await suggest(api, ScriptedModel(postgres_versus_mysql("potential_contradiction")))
    document = read_suggestions(SCOPES[1], paths(api)(SECOND)).document
    assert document is not None
    [suggestion] = document.suggestions
    reviewed = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion.suggestion_id}",
        json={"review": "rejected", "replaces": first.revision},
    )
    assert reviewed.status_code == 200, reviewed.text

    rerun = await suggest(api, ScriptedModel(postgres_versus_mysql("related_discussion")))
    after = read_suggestions(SCOPES[1], paths(api)(SECOND)).document

    assert after is not None
    assert (rerun.kept_reviews, rerun.suggestions, rerun.dropped) == (1, 0, 1)
    assert [(item.relationship, item.review.state) for item in after.suggestions] == [
        ("potential_contradiction", "rejected")
    ]


async def test_a_meeting_without_earlier_meetings_makes_no_call(api: MemoryHarness) -> None:
    model = ScriptedModel(postgres_versus_mysql("potential_contradiction"))

    outcome = await suggest(api, model, meeting_id=FIRST)

    assert (outcome.calls, outcome.suggestions) == (0, 0)
    assert model.requests == []


async def test_an_unknown_meeting_is_not_found(api: MemoryHarness) -> None:
    model = ScriptedModel(postgres_versus_mysql("related_discussion"))

    with pytest.raises(FakeYouError, match="not found"):
        await suggest(api, model, meeting_id="nope")


async def test_the_embedder_batches_requests_and_keeps_their_order() -> None:
    sent: list[list[str]] = []

    async def create(**request: Any) -> Any:
        sent.append(request["input"])
        return SimpleNamespace(
            data=[SimpleNamespace(embedding=[float(len(text))]) for text in request["input"]]
        )

    client = cast(AsyncOpenAI, SimpleNamespace(embeddings=SimpleNamespace(create=create)))
    texts = [f"claim {index}" for index in range(70)]

    vectors = await OpenAITextEmbedder(client, "granite").embed(texts)

    assert [len(batch) for batch in sent] == [32, 32, 6]
    assert vectors == [[float(len(text))] for text in texts]
