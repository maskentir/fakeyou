import asyncio
import json
from pathlib import Path
from typing import Any, cast

import pytest
from langchain_core.messages import AIMessage

from fakeyou.conversation.turn_judge import (
    JudgeCache,
    JudgeLine,
    JudgeWindow,
    ModelTurnJudge,
    WindowSource,
)
from fakeyou.foundation.speakers import UNIDENTIFIED_PARTICIPANT
from fakeyou.observability.model_inputs import digest, journal_model_inputs
from fakeyou.persistence.record import MeetingRecord
from fakeyou.session.identity import Participant, PresenceFact, PresenceStatus
from tests._conversation_fakes import ScriptedJudge, ToolCallingFakeModel, judged
from tests._conversation_support import event, voiced_event
from tests._persistence_fakes import RecordingJournal


def _record(tmp_path: Path) -> MeetingRecord:
    return MeetingRecord(tmp_path / "record.jsonl")


def test_the_window_holds_speech_and_the_twin_in_order(tmp_path: Path) -> None:
    record = _record(tmp_path)
    record.add_transcript(event("t1", "Rani, when is the beta?", participant_id="ayu"))
    record.add_twin_speech("The beta is on 14 October.")
    latest = voiced_event("t2", "and the launch?", participant_id="unknown", voice_clusters=("A",))
    record.add_transcript(latest)

    window = WindowSource(record, window_lines=8).for_final(
        latest, twin_speaking=False, purpose="final"
    )

    assert [(line.speaker, line.twin) for line in window.earlier] == [
        ("ayu", False),
        ("twin", True),
    ]
    assert window.latest == JudgeLine(speaker="voice A", text="and the launch?")
    record.close()


def test_the_window_carries_the_transcript_it_came_from(tmp_path: Path) -> None:
    record = _record(tmp_path)
    latest = event("t9", "Rani, when is the beta?", participant_id="ayu")
    record.add_transcript(latest)

    window = WindowSource(record, window_lines=8).for_final(
        latest, twin_speaking=False, purpose="final"
    )

    assert window.transcript_id == "t9"
    record.close()


def test_an_interim_window_has_no_transcript(tmp_path: Path) -> None:
    record = _record(tmp_path)

    window = WindowSource(record, window_lines=8).for_interim(
        "still talking", twin_speaking=True, purpose="interim", history_seq=None
    )

    assert window.transcript_id is None
    record.close()


def test_the_window_keeps_only_the_latest_lines(tmp_path: Path) -> None:
    record = _record(tmp_path)
    for index in range(5):
        record.add_transcript(event(f"t{index}", f"line {index}"))

    window = WindowSource(record, window_lines=2).for_interim(
        "still talking", twin_speaking=True, purpose="interim", history_seq=None
    )

    assert [line.text for line in window.earlier] == ["line 3", "line 4"]
    assert window.latest.speaker == UNIDENTIFIED_PARTICIPANT
    assert window.twin_speaking is True
    record.close()


def test_only_a_final_that_adds_nothing_shares_the_key_of_its_interim() -> None:
    earlier = (JudgeLine("ayu", "hello"),)
    interim = JudgeWindow(earlier, JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, when is the beta?"))
    same = JudgeWindow(earlier, JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, when is the beta?"))
    punctuated = JudgeWindow(earlier, JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani when is the beta?"))
    attributed = JudgeWindow(earlier, JudgeLine("ayu", "Rani, when is the beta?"))

    assert interim.key == same.key
    assert interim.key != punctuated.key
    assert interim.key != attributed.key


async def test_the_cache_asks_once_for_the_same_window() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.01)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine("ayu", "Rani, hi"))

    assert cache.prefetch(window) is True
    assert cache.prefetch(window) is False
    first, second = await asyncio.gather(cache.judgement(window), cache.judgement(window))

    assert first.action == second.action == "reply"
    assert len(judge.windows) == 1


async def test_a_new_line_keeps_the_judgement_in_flight() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    cache.prefetch(JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani when")))

    window = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani when is it"))
    latest = await cache.judgement(window)

    assert latest.action == "reply"
    assert [window.latest.text for window in judge.windows] == ["Rani when", "Rani when is it"]


async def test_several_interims_are_judged_at_the_same_time() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    windows = [
        JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, f"Rani when is it {index}"))
        for index in range(3)
    ]

    for window in windows:
        assert cache.prefetch(window) is True

    judgements = await asyncio.gather(*(cache.judgement(window) for window in windows))

    assert [judgement.action for judgement in judgements] == ["reply"] * 3
    assert len(judge.windows) == 3


async def test_the_cache_keeps_the_judgement_of_a_finished_line() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.0)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani when is it"))

    await cache.judgement(window)

    assert cache.prefetch(window) is False
    assert len(judge.windows) == 1


async def test_completed_returns_only_a_finished_judgement() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine("ayu", "Rani, hi"))

    assert cache.completed(window) is None
    cache.prefetch(window)
    assert cache.completed(window) is None

    judgement = await cache.judgement(window)

    assert cache.completed(window) is judgement
    assert cache.completed(JudgeWindow((), JudgeLine("ayu", "unseen"))) is None


async def test_completed_hides_a_failed_judgement() -> None:
    cache = JudgeCache(ScriptedJudge(fail=ConnectionError("down")))
    window = JudgeWindow((), JudgeLine("ayu", "Rani?"))
    cache.prefetch(window)
    with pytest.raises(ConnectionError):
        await cache.judgement(window)

    assert cache.completed(window) is None


async def test_a_failed_judgement_surfaces_to_the_caller() -> None:
    cache = JudgeCache(ScriptedJudge(fail=ConnectionError("down")))

    with pytest.raises(ConnectionError):
        await cache.judgement(JudgeWindow((), JudgeLine("ayu", "Rani?")))


async def test_the_model_judge_reads_its_structured_output() -> None:
    payload = {
        "heard": "When is the beta?",
        "finished": True,
        "backchannel": False,
        "addressee": "twin",
        "action": "reply",
        "confidence": 0.8,
        "owner_claim": False,
    }
    model = ToolCallingFakeModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": "TurnJudgement", "args": payload, "id": "j"}]
            )
        ]
    )
    judge = ModelTurnJudge(model, twin_names=("Rani",), timeout_seconds=1.0, owner_names=("Rani",))

    result = await judge.judge(
        JudgeWindow((JudgeLine("twin", "Hi.", twin=True),), JudgeLine("ayu", "Rani, beta?"))
    )

    assert result.action == "reply"
    sent = json.loads(model.seen[-1][-1].text)
    assert sent["twin_names"] == ["Rani"]
    assert sent["owner_names"] == ["Rani"]
    assert sent["owner_names_note"].startswith("owner_names are the people")
    assert set(sent) == {
        "twin_names",
        "owner_names",
        "owner_names_note",
        "twin_is_speaking",
        "human_speakers",
        "participants",
        "presence",
        "sole_human_responder",
        "earlier",
        "latest",
        "latest_names_twin",
    }
    assert sent["earlier"] == [{"speaker": "twin", "text": "Hi.", "by_twin": True}]
    assert sent["latest"] == {"speaker": "ayu", "text": "Rani, beta?"}


def claimed(*names: str, status: PresenceStatus = "complete") -> PresenceFact:
    return PresenceFact(
        status=status,
        confirmed_min=len(names),
        plausible_max=len(names) if status == "complete" else None,
        unresolved=0,
        shared_endpoints=0,
        drift=False,
        twin_identified=True,
        participants=tuple(
            Participant(
                f"dev-{name}", name, host=False, voices=(), enrolled=(), claim_conflict=False
            )
            for name in names
        ),
    )


async def test_the_judge_payload_carries_presence_certainty() -> None:
    payload: dict[str, object] = {
        "heard": "can you see my screen?",
        "finished": True,
        "backchannel": False,
        "addressee": "twin",
        "action": "reply",
        "confidence": 0.9,
        "owner_claim": False,
    }

    def respond() -> AIMessage:
        return AIMessage(
            content="", tool_calls=[{"name": "TurnJudgement", "args": payload, "id": "j"}]
        )

    model = ToolCallingFakeModel(responses=[respond(), respond()], seen=[])
    judge = ModelTurnJudge(model, twin_names=("Rani",), timeout_seconds=1.0)

    await judge.judge(
        JudgeWindow(
            earlier=(JudgeLine(speaker="ayu", text="morning"),),
            latest=JudgeLine(speaker="ayu", text="can you see my screen?"),
            presence=claimed("ayu"),
        )
    )
    sent = json.loads(model.seen[-1][-1].text)
    assert sent["owner_names"] == []
    assert "owner_names_note" not in sent
    assert sent["human_speakers"] == ["ayu"]
    assert sent["participants"] == [{"ref": "p1", "shown_as": "ayu", "name_is": "claimed"}]
    assert sent["presence"] == {
        "status": "complete",
        "confirmed_min": 1,
        "plausible_max": 1,
        "unresolved": 0,
    }
    assert sent["sole_human_responder"] is True

    await judge.judge(
        JudgeWindow(
            earlier=(JudgeLine(speaker="ayu", text="morning"),),
            latest=JudgeLine(speaker="budi", text="can everyone see my screen?"),
            presence=claimed("ayu", status="incomplete"),
        )
    )
    sent = json.loads(model.seen[-1][-1].text)
    assert sent["human_speakers"] == ["ayu", "budi"]
    assert sent["latest"] == {"speaker": "budi", "text": "can everyone see my screen?"}
    assert sent["presence"]["plausible_max"] is None
    assert sent["sole_human_responder"] is False


async def test_the_judge_reports_own_action_questions_and_language() -> None:
    payload = {
        "heard": "Rani, did you raise your hand earlier?",
        "finished": True,
        "backchannel": False,
        "addressee": "twin",
        "action": "reply",
        "confidence": 0.9,
        "owner_claim": False,
        "state_question": "own_action_status",
        "language": "id",
    }
    model = ToolCallingFakeModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": "TurnJudgement", "args": payload, "id": "j"}]
            )
        ]
    )
    judge = ModelTurnJudge(model, twin_names=("Rani",), timeout_seconds=1.0)

    result = await judge.judge(
        JudgeWindow(earlier=(), latest=JudgeLine("ayu", "Rani, did you raise your hand earlier?"))
    )

    assert result.state_question == "own_action_status"
    assert result.language == "id"


async def test_each_judge_call_records_who_asked_and_the_window_key() -> None:
    journal = RecordingJournal()
    payload = {
        "heard": "When is the beta?",
        "finished": True,
        "backchannel": False,
        "addressee": "twin",
        "action": "reply",
        "confidence": 0.8,
        "owner_claim": False,
    }
    model = ToolCallingFakeModel(
        responses=[
            AIMessage(
                content="", tool_calls=[{"name": "TurnJudgement", "args": payload, "id": "j"}]
            )
        ]
    )
    judge = ModelTurnJudge(
        journal_model_inputs(model, journal, "judge"), twin_names=("Rani",), timeout_seconds=1.0
    )
    window = JudgeWindow((), JudgeLine("ayu", "Rani, beta?"), transcript_id="t1", purpose="final")

    await judge.judge(window)

    [row] = journal.events("model_input_recorded")
    assert row["judge_purpose"] == "final"
    assert row["judge_key"] == digest(window.key)
    assert row["transcript_id"] == "t1"


def test_the_purpose_of_a_window_does_not_split_the_cache_key() -> None:
    line = JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, beta?")

    assert (
        JudgeWindow((), line, purpose="interim").key
        == JudgeWindow((), line, purpose="early_hold").key
    )


def test_an_interim_window_holds_only_lines_recorded_before_it_was_heard(
    tmp_path: Path,
) -> None:
    record = _record(tmp_path)
    record.add_transcript(event("t0", "line 0"))
    heard_at = record.last_seq
    record.add_transcript(event("t1", "Rani, beta?"))

    window = WindowSource(record, window_lines=8).for_interim(
        "Rani, beta?", twin_speaking=False, purpose="interim", history_seq=heard_at
    )

    assert [line.text for line in window.earlier] == ["line 0"]


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Rani, can we ship the beta on Friday?", True),
        ("Hi Rani, can you hear me?", True),
        ("Rani Twin, when is the beta?", True),
        ("The launch checklist belongs to Rani.", False),
        ("Budi will ask Rani about the budget.", False),
    ],
)
def test_the_owner_s_name_addresses_the_twin_only_as_a_vocative(
    tmp_path: Path, text: str, *, named: bool
) -> None:
    record = _record(tmp_path)
    latest = event("t1", text, participant_id="ayu")
    record.add_transcript(latest)

    window = WindowSource(
        record, window_lines=8, twin_names=("Rani Twin",), owner_names=("Rani",)
    ).for_final(latest, twin_speaking=False, purpose="final")

    assert window.names_twin is named
    record.close()


async def test_the_cache_cancels_the_oldest_speculative_prefetches_over_the_bound() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.2)
    cache = JudgeCache(judge)
    windows = [
        JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, f"Rani when is it {index}"))
        for index in range(6)
    ]

    for window in windows:
        assert cache.prefetch(window) is True
    await asyncio.sleep(0.05)

    assert [window.latest.text for window in judge.windows] == [
        window.latest.text for window in windows[2:]
    ]
    latest = await cache.judgement(windows[-1])
    assert latest.action == "reply"


async def test_the_cache_never_cancels_a_final_prefetch_over_the_bound() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    final = JudgeWindow(
        (), JudgeLine("ayu", "Rani, when is it?"), purpose="final", transcript_id="t1"
    )
    cache.prefetch(final)
    for index in range(6):
        cache.prefetch(
            JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, f"Rani when is it {index}"))
        )

    result = await cache.judgement(final)

    assert result.action == "reply"


class _GatedStructured:
    def __init__(self) -> None:
        self.entered: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def ainvoke(self, messages: list[Any], config: Any = None) -> dict[str, object]:
        del config
        label = str(json.loads(messages[-1].content)["latest"]["text"])
        self.entered.append(label)
        self.started.set()
        if len(self.entered) == 1:
            await self.release.wait()
        return {
            "heard": label,
            "finished": True,
            "backchannel": False,
            "addressee": "twin",
            "action": "reply",
            "confidence": 0.9,
            "owner_claim": False,
        }


class _GatedModel:
    def __init__(self, structured: _GatedStructured) -> None:
        self._structured = structured

    def with_structured_output(self, _schema: Any) -> _GatedStructured:
        return self._structured


async def test_a_final_judgement_is_not_queued_behind_speculative_work() -> None:
    structured = _GatedStructured()
    judge = ModelTurnJudge(
        cast(ToolCallingFakeModel, _GatedModel(structured)),
        twin_names=("Rani",),
        timeout_seconds=5.0,
        concurrency=1,
    )
    low_first = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "low one"))
    low_second = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "low two"))
    final = JudgeWindow((), JudgeLine("ayu", "final one"), purpose="final", transcript_id="t9")

    first = asyncio.create_task(judge.judge(low_first))
    await structured.started.wait()
    second = asyncio.create_task(judge.judge(low_second))
    await asyncio.sleep(0)
    final_task = asyncio.create_task(judge.judge(final))
    await asyncio.sleep(0)
    structured.release.set()
    await asyncio.gather(first, second, final_task)

    assert structured.entered == ["low one", "final one", "low two"]


async def test_a_final_sharing_an_interim_window_is_promoted_past_the_bound() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    interim = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, when is it"))
    final = JudgeWindow(
        (),
        JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, when is it"),
        purpose="final",
        transcript_id="t1",
    )

    assert cache.prefetch(interim) is True
    assert cache.prefetch(final) is False
    for index in range(6):
        cache.prefetch(
            JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, f"Rani when is it {index}"))
        )
    await asyncio.sleep(0.1)

    assert cache.completed(interim) is not None


async def test_the_bound_never_cancels_an_awaited_speculative_judgement() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.2)
    cache = JudgeCache(judge)
    early = JudgeWindow(
        (), JudgeLine(UNIDENTIFIED_PARTICIPANT, "Rani, when is it"), purpose="early_hold"
    )

    awaiting = asyncio.create_task(cache.judgement(early))
    await asyncio.sleep(0)
    for index in range(6):
        cache.prefetch(
            JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, f"Rani when is it {index}"))
        )

    result = await awaiting
    assert result.action == "reply"


async def test_a_cancelled_speculative_waiter_does_not_block_a_final() -> None:
    structured = _GatedStructured()
    judge = ModelTurnJudge(
        cast(ToolCallingFakeModel, _GatedModel(structured)),
        twin_names=("Rani",),
        timeout_seconds=5.0,
        concurrency=1,
    )
    low_first = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "low one"))
    low_second = JudgeWindow((), JudgeLine(UNIDENTIFIED_PARTICIPANT, "low two"))
    final = JudgeWindow((), JudgeLine("ayu", "final one"), purpose="final", transcript_id="t9")

    first = asyncio.create_task(judge.judge(low_first))
    await structured.started.wait()
    second = asyncio.create_task(judge.judge(low_second))
    await asyncio.sleep(0)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    final_task = asyncio.create_task(judge.judge(final))
    await asyncio.sleep(0)
    structured.release.set()
    await asyncio.gather(first, final_task)

    assert structured.entered == ["low one", "final one"]


async def test_watch_fires_when_the_judgement_completes() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine("ayu", "Rani, hi"))
    seen: list[tuple[JudgeWindow, str]] = []

    cache.watch(window, lambda watched, judgement: seen.append((watched, judgement.action)))
    assert seen == []

    await asyncio.sleep(0.12)

    assert seen == [(window, "reply")]


async def test_watch_on_a_finished_judgement_fires_immediately() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.0)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine("ayu", "Rani, hi"))
    await cache.judgement(window)
    seen: list[str] = []

    cache.watch(window, lambda _watched, judgement: seen.append(judgement.action))

    assert seen == ["reply"]


async def test_watch_does_not_fire_for_a_cancelled_judgement() -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    cache = JudgeCache(judge)
    window = JudgeWindow((), JudgeLine("ayu", "Rani, hi"))
    seen: list[str] = []

    cache.watch(window, lambda _watched, judgement: seen.append(judgement.action))
    cache.cancel()
    await asyncio.sleep(0.12)

    assert seen == []
