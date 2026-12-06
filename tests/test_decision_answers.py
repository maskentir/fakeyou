import json
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

import pytest

from fakeyou.api.decisions import decision_answer_ports
from fakeyou.config.settings import Settings
from fakeyou.debrief.decision_answers import AnswerPorts, AnswerRequest
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, SECOND
from tests.test_lineage import EARLY, LATE, MYSQL, POSTGRES, curated, imported, record_ids, seed
from tests.test_lineage_suggest import HashEmbedder


class ScriptedAnswer:
    def __init__(self, cite: Callable[[AnswerRequest], list[dict[str, Any]]]) -> None:
        self._cite = cite
        self.requests: list[AnswerRequest] = []

    async def answer(self, request: AnswerRequest) -> str:
        self.requests.append(request)
        return json.dumps({"statements": self._cite(request)})


def ref_of(request: AnswerRequest, text: str) -> str:
    return next(record.ref for record in request.records if record.text == text)


def billing_answer(request: AnswerRequest) -> list[dict[str, Any]]:
    return [
        {
            "text": "Billing first moved to Postgres 17, then a later meeting kept it on MySQL.",
            "records": [ref_of(request, POSTGRES), ref_of(request, MYSQL)],
        }
    ]


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def answering(api: MemoryHarness, model: ScriptedAnswer) -> None:
    api.app.dependency_overrides[decision_answer_ports] = lambda: AnswerPorts(model, HashEmbedder())


async def ask(api: MemoryHarness, question: str) -> dict[str, Any]:
    response = await api.post("/v1/decisions/ask", json={"question": question})
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_an_answer_cites_the_records_it_rests_on(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    seed(api, SECOND, LATE)
    ids = await record_ids(api)
    model = ScriptedAnswer(billing_answer)
    answering(api, model)

    body = await ask(api, "Where does billing run?")

    [statement] = body["statements"]
    assert (body["status"], body["owner_approved"]) == ("answered", False)
    assert statement["record_ids"] == [ids[FIRST, POSTGRES], ids[SECOND, MYSQL]]
    assert {record["record_id"] for record in body["records"]} == {
        ids[FIRST, POSTGRES],
        ids[SECOND, MYSQL],
    }
    [request] = model.requests
    assert request.question == "Where does billing run?"
    assert request.prompt_version == "decision-answer/v1"


async def test_statements_citing_unknown_records_leave_no_answer(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    answering(api, ScriptedAnswer(lambda _request: [{"text": "Invented.", "records": ["r99"]}]))

    body = await ask(api, "Where does billing run?")

    assert (body["status"], body["statements"], body["records"]) == ("no_evidence", [], [])


async def test_an_owner_without_decisions_gets_no_evidence_without_a_model_call(
    api: MemoryHarness,
) -> None:
    model = ScriptedAnswer(billing_answer)
    answering(api, model)

    body = await ask(api, "Where does billing run?")

    assert body["status"] == "no_evidence"
    assert model.requests == []


async def test_curated_lineage_reaches_the_model(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    seed(api, SECOND, LATE)
    ids = await record_ids(api)
    await imported(
        api,
        curated(SECOND, (ids[FIRST, POSTGRES], ids[SECOND, MYSQL], "potential_contradiction")),
    )
    model = ScriptedAnswer(billing_answer)
    answering(api, model)

    await ask(api, "Where does billing run?")

    [request] = model.requests
    postgres = next(record for record in request.records if record.text == POSTGRES)
    assert postgres.lineage == (
        f"potential_contradiction with later {ref_of(request, MYSQL)} (curated by the owner)",
    )


async def test_an_empty_question_is_refused(api: MemoryHarness) -> None:
    response = await api.post("/v1/decisions/ask", json={"question": ""})

    assert response.status_code == 400


async def test_a_blank_question_is_refused_before_any_work(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    model = ScriptedAnswer(billing_answer)
    answering(api, model)

    response = await api.post("/v1/decisions/ask", json={"question": "   "})

    assert response.status_code == 400
    assert model.requests == []


async def test_missing_answer_configuration_is_a_service_error(api: MemoryHarness) -> None:
    api.settings.memory.embedder.api_key = None

    response = await api.post("/v1/decisions/ask", json={"question": "Where does billing run?"})

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider.unavailable"


class FailingAnswer:
    def __init__(self, raw: str | None) -> None:
        self._raw = raw

    async def answer(self, request: AnswerRequest) -> str:
        del request
        if self._raw is None:
            raise TimeoutError
        return self._raw


@pytest.mark.parametrize("raw", [None, ""], ids=["provider-timeout", "unusable-output"])
async def test_a_failed_answer_is_a_service_error_not_no_evidence(
    api: MemoryHarness, raw: str | None
) -> None:
    seed(api, FIRST, EARLY)
    api.app.dependency_overrides[decision_answer_ports] = lambda: AnswerPorts(
        FailingAnswer(raw), HashEmbedder()
    )

    response = await api.post("/v1/decisions/ask", json={"question": "Where does billing run?"})

    assert response.status_code == 503


class ZeroEmbedder:
    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return [[0.0, 0.0] for _ in texts]


async def test_a_question_no_record_resembles_makes_no_model_call(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    model = ScriptedAnswer(billing_answer)
    api.app.dependency_overrides[decision_answer_ports] = lambda: AnswerPorts(model, ZeroEmbedder())

    body = await ask(api, "Where does billing run?")

    assert body["status"] == "no_evidence"
    assert model.requests == []


async def test_record_embeddings_are_reused_across_questions(api: MemoryHarness) -> None:
    seed(api, FIRST, EARLY)
    embedder = HashEmbedder()
    ports = AnswerPorts(
        ScriptedAnswer(lambda _request: [{"text": "Recorded.", "records": ["r1"]}]), embedder
    )
    api.app.dependency_overrides[decision_answer_ports] = lambda: ports

    await ask(api, "Where does billing run?")
    await ask(api, "Who owns the rollback plan?")

    assert [len(batch) for batch in embedder.calls][2:] == [1]
