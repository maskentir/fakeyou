import asyncio
import base64
import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from evals._provider_doubles import CASSETTES, recorded_judge
from evals._replay_cassette import (
    VOLATILE_RULES,
    CassetteError,
    HeardTranscripts,
    ModelExchange,
    ReplayLedger,
    ReplayMiss,
    SpeechMessage,
    TurnJudgeShape,
    canonical_request,
    matching_digest,
    model_exchange,
    read_cassette,
    request_digest,
)
from fakeyou.conversation.turn_judge import _JUDGE_RULES

ROUTE = "/v1beta/models/gemini-3.1-flash-lite:generateContent"
JUDGE_ROUTE = ROUTE
OTHER_ROUTE = "/v1beta/models/gemini-3.8-flash:generateContent"
JUDGE = "You read a live meeting for a digital twin and decide who the latest line is for."
REPLY = "You are a digital twin for a meeting participant."
PIXELS = b"\xff\xd8\xff\xe0red-shirt-frame"


def _body(
    question: str,
    *,
    system: str = JUDGE,
    history: tuple[str, ...] = (),
    image: bytes | None = None,
    temperature: float = 0.0,
) -> bytes:
    parts: list[dict[str, Any]] = [{"text": question}]
    if image is not None:
        parts.insert(
            0, {"inlineData": {"mimeType": "image/jpeg", "data": base64.b64encode(image).decode()}}
        )
    contents = [{"role": "user", "parts": [{"text": line}]} for line in history]
    contents.append({"role": "user", "parts": parts})
    return json.dumps(
        {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {"temperature": temperature},
        }
    ).encode()


def _answer(text: str) -> tuple[tuple[float, str], ...]:
    return ((0.0, json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]})),)


def _exchange(body: bytes, answer: str, route: str = ROUTE) -> ModelExchange:
    return model_exchange(canonical_request(route, body), 200, "application/json", _answer(answer))


def _write(path: Path, lines: list[ModelExchange | SpeechMessage]) -> Path:
    path.write_text("".join(line.model_dump_json() + "\n" for line in lines), encoding="utf-8")
    return path


def _ledger(tmp_path: Path, *lines: ModelExchange | SpeechMessage) -> ReplayLedger:
    return ReplayLedger.load(_write(tmp_path / "scenario.jsonl", list(lines)), JUDGE_SHAPE)


def _text(answer: ModelExchange | ReplayMiss) -> str:
    assert isinstance(answer, ModelExchange), answer
    return str(json.loads(answer.chunks[0][1])["candidates"][0]["content"]["parts"][0]["text"])


def _speech(clip: str, take: int, text: str) -> SpeechMessage:
    return SpeechMessage(
        kind="speech",
        clip=clip,
        take=take,
        offset=0.5,
        message={"type": "transcript", "transcript": text},
    )


def test_an_identical_request_replays_its_own_recorded_answer(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, _exchange(_body("Twin, raise your hand"), "raise_hand"))

    assert _text(ledger.respond(ROUTE, _body("Twin, raise your hand"))) == "raise_hand"
    assert ledger.summary(HeardTranscripts())["closed"] is True


@pytest.mark.parametrize(
    ("asked", "reason"),
    [
        (_body("Twin, what is the beta date?"), "a different question"),
        (_body("Twin, raise your hand", system=JUDGE + " Be brief."), "a changed system prompt"),
        (_body("Twin, raise your hand", history=("Ayu: hello",)), "different earlier turns"),
        (_body("Twin, raise your hand", temperature=0.7), "a changed inference setting"),
        (_body("Twin, raise your hand", image=PIXELS), "an added image"),
        (_body("Twin, raise your", system=JUDGE), "a shorter interim of the same line"),
    ],
)
def test_a_request_that_differs_in_anything_behavioural_is_refused(
    tmp_path: Path, asked: bytes, reason: str
) -> None:
    ledger = _ledger(tmp_path, _exchange(_body("Twin, raise your hand"), "raise_hand"))

    answer = ledger.respond(ROUTE, asked)

    assert isinstance(answer, ReplayMiss), reason
    assert answer.kind == "unrecorded_request"
    assert ledger.summary(HeardTranscripts())["closed"] is False


def test_a_question_never_receives_another_questions_answer(tmp_path: Path) -> None:
    ledger = _ledger(
        tmp_path,
        _exchange(_body("Twin, raise your hand"), "raise_hand"),
        _exchange(_body("Twin, send a heart"), "send_heart"),
    )

    assert _text(ledger.respond(ROUTE, _body("Twin, send a heart"))) == "send_heart"
    assert _text(ledger.respond(ROUTE, _body("Twin, raise your hand"))) == "raise_hand"
    assert isinstance(ledger.respond(ROUTE, _body("Twin, send a thumbs up")), ReplayMiss)


def test_another_model_route_does_not_share_a_recording(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, _exchange(_body("Twin, raise your hand"), "raise_hand"))

    answer = ledger.respond(
        "/v1beta/models/gemini-3.8-flash:generateContent", _body("Twin, raise your hand")
    )

    assert isinstance(answer, ReplayMiss)


def test_a_changed_frame_cannot_reuse_a_recorded_visual_answer(tmp_path: Path) -> None:
    ledger = _ledger(
        tmp_path, _exchange(_body("What colour is Harun's shirt?", image=PIXELS), "red")
    )

    stale = ledger.respond(ROUTE, _body("What colour is Harun's shirt?", image=PIXELS + b"blue"))
    same = ledger.respond(ROUTE, _body("What colour is Harun's shirt?", image=PIXELS))

    assert isinstance(stale, ReplayMiss)
    assert _text(same) == "red"


def test_the_canonical_request_keeps_image_identity_but_not_image_bytes() -> None:
    request = canonical_request(ROUTE, _body("look", image=PIXELS))

    serialized = json.dumps(request)

    assert base64.b64encode(PIXELS).decode() not in serialized
    assert '"sha256"' in serialized


def test_identical_repeats_are_served_in_recorded_order_and_an_extra_repeat_is_refused(
    tmp_path: Path,
) -> None:
    body = _body("Twin, are you there?")
    ledger = _ledger(tmp_path, _exchange(body, "first"), _exchange(body, "second"))

    answers = [ledger.respond(ROUTE, body) for _ in range(3)]

    assert [_text(answer) for answer in answers[:2]] == ["first", "second"]
    assert isinstance(answers[2], ReplayMiss)
    assert answers[2].kind == "repeated_request"


async def test_concurrent_requests_each_receive_their_own_recording(tmp_path: Path) -> None:
    questions = [f"Twin, question number {index}" for index in range(8)]
    ledger = _ledger(tmp_path, *(_exchange(_body(q), q.upper()) for q in questions))

    async def ask(question: str) -> str:
        await asyncio.sleep(0)
        return _text(ledger.respond(ROUTE, _body(question)))

    answers = await asyncio.gather(*(ask(question) for question in reversed(questions)))

    assert answers == [question.upper() for question in reversed(questions)]


def test_unused_recordings_keep_the_replay_open(tmp_path: Path) -> None:
    ledger = _ledger(
        tmp_path,
        _exchange(_body("Twin, raise your hand"), "raise_hand"),
        _exchange(_body("Twin, lower your hand"), "lower_hand"),
    )

    ledger.respond(ROUTE, _body("Twin, raise your hand"))
    summary: Any = ledger.summary(HeardTranscripts())

    assert summary["closed"] is False
    assert [item["request_sha256"] for item in summary["unused"]] == [
        request_digest(canonical_request(ROUTE, _body("Twin, lower your hand")))
    ]


def test_a_miss_names_the_nearest_recording_only_as_a_diagnostic(tmp_path: Path) -> None:
    ledger = _ledger(tmp_path, _exchange(_body("Twin, raise your hand"), "raise_hand"))

    miss = ledger.respond(ROUTE, _body("Twin, lower your hand"))

    assert isinstance(miss, ReplayMiss)
    assert miss.nearest is not None
    assert "lower" in miss.nearest
    assert "raise" in miss.nearest
    assert ledger.served.total() == 0


def test_each_spoken_take_replays_its_own_recording_even_on_a_reconnect(
    tmp_path: Path,
) -> None:
    ledger = _ledger(
        tmp_path,
        _speech("raise-hand.wav", 1, "Twin, raise your hand"),
        _speech("raise-hand.wav", 2, "Twin, raise your hand please"),
    )

    first = ledger.speech("raise-hand.wav", 1)
    reconnected = ledger.speech("raise-hand.wav", 1)
    second = ledger.speech("raise-hand.wav", 2)
    third = ledger.speech("raise-hand.wav", 3)
    unknown = ledger.speech("leave.wav", 1)

    assert isinstance(first, tuple)
    assert isinstance(second, tuple)
    assert first == reconnected
    assert first[0].message["transcript"] == "Twin, raise your hand"
    assert second[0].message["transcript"] == "Twin, raise your hand please"
    assert isinstance(third, ReplayMiss)
    assert third.kind == "unrecorded_clip"
    assert isinstance(unknown, ReplayMiss)
    assert unknown.kind == "unrecorded_clip"


def test_a_recorded_take_that_is_never_spoken_keeps_the_replay_open(tmp_path: Path) -> None:
    ledger = _ledger(
        tmp_path,
        _speech("raise-hand.wav", 1, "Twin, raise your hand"),
        _speech("leave.wav", 1, "you can leave"),
    )

    ledger.speech("raise-hand.wav", 1)
    summary: Any = ledger.summary(HeardTranscripts())

    assert summary["unused"] == [{"route": "stt", "clip": "leave.wav", "take": 1}]
    assert summary["closed"] is False


@pytest.mark.parametrize(
    ("content", "complaint"),
    [
        ('{"kind": "model", "route": "x"}\n', "does not follow the cassette contract"),
        (
            '{"route": "stt", "clip": "a.wav", "take": "9f48", "offset": 0.1, "message": {}}\n',
            "does not follow",
        ),
        ("not json\n", "does not follow"),
    ],
)
def test_a_malformed_or_outdated_cassette_line_is_rejected(
    tmp_path: Path, content: str, complaint: str
) -> None:
    path = tmp_path / "scenario.jsonl"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(CassetteError, match=complaint):
        ReplayLedger.load(path, JUDGE_SHAPE)


def test_a_recording_whose_digest_does_not_match_its_request_is_rejected(tmp_path: Path) -> None:
    exchange = _exchange(_body("Twin, raise your hand"), "raise_hand")
    tampered = exchange.model_copy(
        update={"request": {**exchange.request, "route": "/v1beta/models/other:generateContent"}}
    )

    with pytest.raises(CassetteError, match="request digest that does not match"):
        _ledger(tmp_path, tampered)


def test_missing_cassettes_and_gapped_takes_are_rejected(tmp_path: Path) -> None:
    with pytest.raises(CassetteError, match="record it"):
        ReplayLedger.load(tmp_path / "absent.jsonl", JUDGE_SHAPE)
    with pytest.raises(CassetteError, match="not numbered"):
        _ledger(tmp_path, _speech("leave.wav", 2, "leave"))


@pytest.mark.parametrize(
    ("body", "complaint"),
    [
        (b"raise your hand", "not JSON"),
        (
            b'{"contents": [{"parts": [{"inlineData": {"data": "not*base64"}}]}]}',
            "not valid base64",
        ),
    ],
)
def test_a_request_that_cannot_be_canonicalised_is_a_fatal_recorded_miss(
    tmp_path: Path, body: bytes, complaint: str
) -> None:
    ledger = _ledger(tmp_path, _exchange(_body("Twin, raise your hand"), "raise_hand"))

    miss = ledger.respond(ROUTE, body)
    summary: Any = ledger.summary(HeardTranscripts())

    assert isinstance(miss, ReplayMiss)
    assert miss.kind == "malformed_request"
    assert complaint in miss.detail
    assert summary["closed"] is False


def test_url_safe_and_standard_base64_of_the_same_image_share_one_identity() -> None:
    pixels = bytes(range(256)) * 3
    standard = base64.b64encode(pixels).decode()
    url_safe = base64.urlsafe_b64encode(pixels).decode()

    def asked(data: str) -> dict[str, Any]:
        part = {"inlineData": {"mimeType": "image/jpeg", "data": data}}
        return canonical_request(ROUTE, json.dumps({"contents": [{"parts": [part]}]}).encode())

    assert standard != url_safe
    assert request_digest(asked(standard)) == request_digest(asked(url_safe))


def test_volatile_rules_are_declared_and_named() -> None:
    assert all(rule.name and rule.placeholder for rule in VOLATILE_RULES)
    assert len({rule.name for rule in VOLATILE_RULES}) == len(VOLATILE_RULES)


JUDGE_CASSETTE = CASSETTES / "sim-s1.jsonl"


def _recorded_judge_body() -> dict[str, Any]:
    for line in read_cassette(JUDGE_CASSETTE):
        if isinstance(line, ModelExchange) and line.route == JUDGE_ROUTE:
            body = dict(line.request["body"])
            if body.get("systemInstruction") == {"parts": [{"text": _JUDGE_RULES}]}:
                return body
    raise AssertionError("the s1 cassette has no turn-judge request")


JUDGE_SHAPE = TurnJudgeShape(
    JUDGE_ROUTE, {k: v for k, v in _recorded_judge_body().items() if k != "contents"}
)


def _window(latest: str, *, route_body: dict[str, Any] | None = None, **window: Any) -> bytes:
    body = copy.deepcopy(route_body or _recorded_judge_body())
    reading = json.loads(body["contents"][0]["parts"][0]["text"])
    reading["latest"]["text"] = latest
    reading.update(window)
    body["contents"][0]["parts"][0]["text"] = json.dumps(reading)
    return json.dumps(body).encode()


def _heard(interim: tuple[str, ...], final: tuple[str, ...]) -> HeardTranscripts:
    heard = HeardTranscripts()
    for text in interim:
        heard.note({"type": "transcript", "transcript": f" {text}", "final": False})
    for text in final:
        heard.note({"type": "transcript", "transcript": f" {text}", "final": True})
    return heard


ABANDONED = "Rani Twin, can you"
SPOKEN = "Rani Twin, can you walk me through it?"


def _judged(tmp_path: Path) -> ReplayLedger:
    return _ledger(tmp_path, _exchange(_window(SPOKEN), "reply", route=JUDGE_ROUTE))


def _abandoned_heard() -> HeardTranscripts:
    return _heard(("Rani Twin, can", ABANDONED), (SPOKEN,))


def test_every_recorded_turn_judge_request_has_the_production_judge_shape() -> None:
    judge = recorded_judge()
    judged = [
        line
        for path in sorted(CASSETTES.glob("*.jsonl"))
        for line in read_cassette(path)
        if isinstance(line, ModelExchange)
        and line.request["body"].get("systemInstruction") == {"parts": [{"text": _JUDGE_RULES}]}
    ]

    assert judged
    assert all(judge.latest(line.request) for line in judged)


def test_a_moments_payload_keeps_its_owner_names_under_canonicalization() -> None:
    moments = json.dumps(
        {
            "twin_names": ["Rani Twin"],
            "owner_names": ["Rani"],
            "lines": [{"speaker": "ayu", "text": "hello"}],
            "candidate_sources": [],
        }
    )
    body = {"contents": [{"role": "user", "parts": [{"text": moments}]}]}

    canonical = canonical_request(JUDGE_ROUTE, json.dumps(body).encode())

    assert '"owner_names": ["Rani"]' in canonical["body"]["contents"][0]["parts"][0]["text"]


def test_the_judge_shape_latest_tolerates_the_owner_listing() -> None:
    body = json.loads(_window(SPOKEN))
    window = json.loads(body["contents"][0]["parts"][0]["text"])
    window["owner_names"] = ["Rani"]
    window["owner_names_note"] = "people the twin stands in for"
    body["contents"][0]["parts"][0]["text"] = json.dumps(window, ensure_ascii=False)

    assert JUDGE_SHAPE.latest({"route": JUDGE_ROUTE, "body": body}) == SPOKEN


def test_the_owner_listing_does_not_change_the_canonical_judge_request() -> None:
    recorded_body = json.loads(_window(SPOKEN))
    window = json.loads(recorded_body["contents"][0]["parts"][0]["text"])
    window["owner_names"] = ["Rani"]
    window["owner_names_note"] = "people the twin stands in for"
    recorded_body["contents"][0]["parts"][0]["text"] = json.dumps(window, ensure_ascii=False)
    incoming = json.dumps(recorded_body).encode()

    assert request_digest(canonical_request(JUDGE_ROUTE, incoming)) == matching_digest(
        {"route": JUDGE_ROUTE, "body": json.loads(_window(SPOKEN))}, VOLATILE_RULES
    )


def test_empty_twin_names_do_not_change_the_canonical_judge_request() -> None:
    recorded_body = json.loads(_window(SPOKEN))
    window = json.loads(recorded_body["contents"][0]["parts"][0]["text"])
    assert window["twin_names"][0] == ""
    window["twin_names"] = [name for name in window["twin_names"] if name]
    recorded_body["contents"][0]["parts"][0]["text"] = json.dumps(window, ensure_ascii=False)
    incoming = json.dumps(recorded_body).encode()

    assert request_digest(canonical_request(JUDGE_ROUTE, incoming)) == matching_digest(
        {"route": JUDGE_ROUTE, "body": json.loads(_window(SPOKEN))}, VOLATILE_RULES
    )


def test_the_judge_shape_comes_from_exactly_one_recorded_production_frame() -> None:
    recorded = _exchange(_window(SPOKEN), "reply", route=JUDGE_ROUTE)
    drifted = _exchange(_changed(SPOKEN, _widened_action_enum), "reply", route=JUDGE_ROUTE)

    assert TurnJudgeShape.captured(JUDGE_ROUTE, [recorded, recorded]) == JUDGE_SHAPE
    with pytest.raises(CassetteError, match="found 2"):
        TurnJudgeShape.captured(JUDGE_ROUTE, [recorded, drifted])
    with pytest.raises(CassetteError, match="found 0"):
        TurnJudgeShape.captured(OTHER_ROUTE, [recorded])


def test_an_unrecorded_judgement_of_an_abandoned_interim_is_reported_but_not_fatal(
    tmp_path: Path,
) -> None:
    ledger = _judged(tmp_path)

    miss = ledger.respond(JUDGE_ROUTE, _window(ABANDONED))
    served = ledger.respond(JUDGE_ROUTE, _window(SPOKEN))
    summary: Any = ledger.summary(_abandoned_heard())

    assert isinstance(miss, ReplayMiss)
    assert _text(served) == "reply"
    assert summary["closed"] is True
    assert summary["misses"] == []
    assert [item["judge_latest"] for item in summary["speculative_misses"]] == [ABANDONED]


def test_a_repeated_judgement_is_fatal_even_when_its_text_was_only_an_interim(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, _exchange(_window(ABANDONED), "silent", route=JUDGE_ROUTE))

    first = ledger.respond(JUDGE_ROUTE, _window(ABANDONED))
    again = ledger.respond(JUDGE_ROUTE, _window(ABANDONED))
    summary: Any = ledger.summary(_abandoned_heard())

    assert _text(first) == "silent"
    assert isinstance(again, ReplayMiss)
    assert again.kind == "repeated_request"
    assert summary["closed"] is False
    assert summary["speculative_misses"] == []
    assert [item["kind"] for item in summary["misses"]] == ["repeated_request"]


def test_an_unrecorded_judgement_asked_twice_is_fatal_on_the_second_ask(
    tmp_path: Path,
) -> None:
    ledger = _judged(tmp_path)

    first = ledger.respond(JUDGE_ROUTE, _window(ABANDONED))
    second = ledger.respond(JUDGE_ROUTE, _window(ABANDONED))
    ledger.respond(JUDGE_ROUTE, _window(SPOKEN))
    summary: Any = ledger.summary(_abandoned_heard())

    assert isinstance(first, ReplayMiss)
    assert isinstance(second, ReplayMiss)
    assert (first.kind, second.kind) == ("unrecorded_request", "repeated_request")
    assert summary["closed"] is False
    assert [item["kind"] for item in summary["speculative_misses"]] == ["unrecorded_request"]
    assert [item["kind"] for item in summary["misses"]] == ["repeated_request"]


def test_a_malformed_request_and_an_unrecorded_clip_are_fatal_beside_interim_text(
    tmp_path: Path,
) -> None:
    ledger = _judged(tmp_path)

    ledger.respond(JUDGE_ROUTE, b'{"contents": [')
    ledger.speech("sim-greeting", 1)
    ledger.respond(JUDGE_ROUTE, _window(SPOKEN))
    summary: Any = ledger.summary(_abandoned_heard())

    assert summary["closed"] is False
    assert summary["speculative_misses"] == []
    assert [item["kind"] for item in summary["misses"]] == ["malformed_request", "unrecorded_clip"]


def test_a_judgement_of_text_that_became_final_is_never_treated_as_speculative(
    tmp_path: Path,
) -> None:
    ledger = _ledger(
        tmp_path, _exchange(_window("Rani Twin, raise your hand"), "raise", route=JUDGE_ROUTE)
    )
    spoken = "Rani Twin, raise your hand please"

    ledger.respond(JUDGE_ROUTE, _window(spoken))
    summary: Any = ledger.summary(_heard((spoken,), (spoken,)))

    assert summary["closed"] is False
    assert summary["speculative_misses"] == []
    assert summary["misses"][0]["judge_latest"] == spoken


def _reply_with_latest(latest: str) -> bytes:
    window = {"earlier": [], "latest": {"speaker": "Speaker A", "text": latest}}
    return _body(json.dumps(window), system=REPLY)


def _role_swapped(latest: str) -> bytes:
    body = json.loads(_window(latest))
    body["contents"][0]["role"] = "model"
    return json.dumps(body).encode()


def _second_turn(latest: str) -> bytes:
    body = json.loads(_window(latest))
    body["contents"].insert(0, {"role": "user", "parts": [{"text": "earlier"}]})
    return json.dumps(body).encode()


def _other_instruction(latest: str) -> bytes:
    body = json.loads(_window(latest))
    body["systemInstruction"] = {"parts": [{"text": REPLY}]}
    return json.dumps(body).encode()


def _changed(latest: str, change: Callable[[dict[str, Any]], object]) -> bytes:
    body = json.loads(_window(latest))
    change(body)
    return json.dumps(body).encode()


def _schema(body: dict[str, Any]) -> dict[str, Any]:
    schema: dict[str, Any] = body["generationConfig"]["responseJsonSchema"]
    return schema


def _without_owner_claim(body: dict[str, Any]) -> None:
    schema = _schema(body)
    del schema["properties"]["owner_claim"]
    schema["required"] = [name for name in schema.get("required", []) if name != "owner_claim"]


def _widened_action_enum(body: dict[str, Any]) -> None:
    _schema(body)["properties"]["action"]["enum"].append("interrupt")


def _retyped_field(body: dict[str, Any]) -> None:
    _schema(body)["properties"]["confidence"]["type"] = "string"


def _retitled(body: dict[str, Any]) -> None:
    _schema(body)["title"] = "Reply"


@pytest.mark.parametrize(
    ("route", "asked"),
    [
        (JUDGE_ROUTE, _reply_with_latest(ABANDONED)),
        (OTHER_ROUTE, _window(ABANDONED)),
        (JUDGE_ROUTE.replace(":generateContent", ":streamGenerateContent"), _window(ABANDONED)),
        (JUDGE_ROUTE, _role_swapped(ABANDONED)),
        (JUDGE_ROUTE, _second_turn(ABANDONED)),
        (JUDGE_ROUTE, _other_instruction(ABANDONED)),
        (JUDGE_ROUTE, _changed(ABANDONED, _retitled)),
        (JUDGE_ROUTE, _changed(ABANDONED, _without_owner_claim)),
        (JUDGE_ROUTE, _changed(ABANDONED, _widened_action_enum)),
        (JUDGE_ROUTE, _changed(ABANDONED, _retyped_field)),
        (
            JUDGE_ROUTE,
            _changed(ABANDONED, lambda body: body["generationConfig"].update(temperature=0.9)),
        ),
        (
            JUDGE_ROUTE,
            _changed(
                ABANDONED,
                lambda body: body["generationConfig"].update(
                    thinkingConfig={"thinking_level": "HIGH"}
                ),
            ),
        ),
        (
            JUDGE_ROUTE,
            _changed(ABANDONED, lambda body: body["generationConfig"].update(candidateCount=2)),
        ),
        (
            JUDGE_ROUTE,
            _changed(
                ABANDONED,
                lambda body: body["generationConfig"].update(responseMimeType="text/plain"),
            ),
        ),
        (JUDGE_ROUTE, _changed(ABANDONED, lambda body: body.pop("safetySettings"))),
        (
            JUDGE_ROUTE,
            _changed(ABANDONED, lambda body: body.update(cachedContent="cachedContents/x")),
        ),
        (
            JUDGE_ROUTE,
            _changed(ABANDONED, lambda body: body.update(tools=[{"functionDeclarations": []}])),
        ),
        (JUDGE_ROUTE, _window(ABANDONED, reply_hint="extra")),
    ],
    ids=[
        "reply_request_with_latest_field",
        "other_model",
        "streaming_route",
        "model_role",
        "extra_turn",
        "other_system_instruction",
        "schema_retitled",
        "schema_without_owner_claim",
        "schema_enum_widened",
        "schema_field_retyped",
        "temperature_added",
        "thinking_changed",
        "candidate_count_changed",
        "output_format_changed",
        "safety_settings_dropped",
        "cached_content_added",
        "tools_added",
        "extra_window_field",
    ],
)
def test_only_the_production_turn_judge_request_can_be_speculative(
    tmp_path: Path, route: str, asked: bytes
) -> None:
    ledger = _judged(tmp_path)

    ledger.respond(route, asked)
    ledger.respond(JUDGE_ROUTE, _window(SPOKEN))
    summary: Any = ledger.summary(_abandoned_heard())

    assert summary["closed"] is False
    assert summary["speculative_misses"] == []
    assert [item["kind"] for item in summary["misses"]] == ["unrecorded_request"]


def test_an_unused_judgement_is_fatal_unless_its_text_was_only_ever_an_interim(
    tmp_path: Path,
) -> None:
    ledger = _ledger(
        tmp_path,
        _exchange(_window("Rani Twin, can"), "silent", route=JUDGE_ROUTE),
        _exchange(_window("Rani Twin, raise your hand"), "raise", route=JUDGE_ROUTE),
        _exchange(_reply_with_latest("Rani Twin, can"), "reply", route=JUDGE_ROUTE),
    )

    summary: Any = ledger.summary(_heard(("Rani Twin, can",), ("Rani Twin, raise your hand",)))

    assert [item["judge_latest"] for item in summary["speculative_unused"]] == ["Rani Twin, can"]
    assert [item["judge_latest"] for item in summary["unused"]] == [
        "Rani Twin, raise your hand",
        None,
    ]
    assert summary["closed"] is False


def test_a_route_no_double_serves_is_a_fatal_miss(tmp_path: Path) -> None:
    ledger = _judged(tmp_path)

    ledger.refuse("/memory/chat/completions")
    ledger.respond(JUDGE_ROUTE, _window(SPOKEN))
    summary: Any = ledger.summary(_abandoned_heard())

    assert summary["closed"] is False
    assert summary["misses"][0]["route"] == "/memory/chat/completions"


@pytest.mark.parametrize(
    ("recorded", "asked"),
    [
        ("The beta launch is 14 October 2026.", "The beta launch is 21 October 2026."),
        ("Slide 2 of 20", "Slide 20 of 20"),
        ("evidence ref 3f9a1c2b7d4e", "evidence ref 3f9a1c2b7d4f"),
        ("2026-11-19T18:48:17Z", "2026-11-19T18:48:18Z"),
    ],
)
def test_no_normalisation_hides_a_changed_value(tmp_path: Path, recorded: str, asked: str) -> None:
    ledger = _ledger(tmp_path, _exchange(_body(recorded), "recorded"))

    assert isinstance(ledger.respond(ROUTE, _body(asked)), ReplayMiss)


def _view(latency: int, seconds: int = 4) -> bytes:
    view = {"screen": {"title": "Plan", "vision_latency_ms": latency, "seconds_ago": seconds}}
    return _body("Meeting view: " + json.dumps(view))


def test_only_measured_latency_and_elapsed_seconds_are_treated_as_volatile(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, _exchange(_view(2901), "described"), _exchange(_view(2901), "again"))

    jittered = ledger.respond(ROUTE, _view(2903))
    later = ledger.respond(ROUTE, _view(2901, seconds=5))
    retitled = ledger.respond(ROUTE, _view(2901).replace(b"Plan", b"Plot"))

    assert _text(jittered) == "described"
    assert _text(later) == "again"
    assert isinstance(retitled, ReplayMiss)
    assert [rule.name for rule in VOLATILE_RULES] == ["vision_latency_ms", "seconds_ago"]


def test_recordings_made_before_a_volatile_rule_still_match_under_it(tmp_path: Path) -> None:
    unruled = model_exchange(
        canonical_request(ROUTE, _view(2901), rules=()), 200, "application/json", _answer("seen")
    )
    ledger = _ledger(tmp_path, unruled)

    assert _text(ledger.respond(ROUTE, _view(3120))) == "seen"


def _structured_view(latency: int, frames: int = 1) -> bytes:
    response = {"screen": {"vision_latency_ms": latency, "frames": frames}}
    parts = [{"functionResponse": {"name": "meeting_view", "response": response}}]
    return json.dumps({"contents": [{"role": "user", "parts": parts}]}).encode()


def test_a_measured_value_is_volatile_as_a_structured_field_and_nothing_else_is(
    tmp_path: Path,
) -> None:
    ledger = _ledger(tmp_path, _exchange(_structured_view(2888), "seen"))

    jittered = ledger.respond(ROUTE, _structured_view(2959))
    changed = ledger.respond(ROUTE, _structured_view(2888, frames=2))

    assert _text(jittered) == "seen"
    assert isinstance(changed, ReplayMiss)


def test_an_unused_reply_is_speculative_when_its_turn_was_served_by_another_route(
    tmp_path: Path,
) -> None:
    stream_route = "/v1beta/models/gemini-3.1-flash-lite:streamGenerateContent"
    question = "Twin, raise your hand"
    ledger = _ledger(
        tmp_path,
        _exchange(_body(question, system=REPLY), "streamed", route=stream_route),
        _exchange(_body(question, system=REPLY), "invoked", route=ROUTE),
    )

    ledger.respond(stream_route, _body(question, system=REPLY))
    summary: Any = ledger.summary(_heard((), (question,)))

    assert summary["closed"] is True
    assert summary["unused"] == []
    assert [item["route"] for item in summary["speculative_unused"]] == [ROUTE]
