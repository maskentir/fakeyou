import asyncio
import json
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import cast, override

import pytest
from playwright.async_api import Page

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.actor import EarlyOptions, says_more
from fakeyou.conversation.meeting_turns import MeetingTurns, TurnInteraction, build_meeting_turns
from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.conversation.turn_graph import CHAT_ALREADY_SENT_LINES, PlannedTurn, TurnPlanning
from fakeyou.conversation.turn_judge import JudgeWindow, TurnJudgement
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.meet.meet_actions import MeetActionResult
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.observability.journal import Journal
from fakeyou.orchestration import commands as runner_module
from fakeyou.orchestration.commands import CommandRunner
from fakeyou.orchestration.kernel_port import KernelPort
from fakeyou.session.commands import CommandOutcome, CommandSpec
from fakeyou.session.intent import Reading, intent_of
from fakeyou.session.planner import plan_turn
from fakeyou.session.policy import Actor, Channel, Grant, authorize
from tests._audio_fakes import FakeReplyAudio
from tests._conversation_fakes import FakeResponder, ScriptedJudge, judged
from tests._conversation_support import event
from tests._persistence_fakes import RecordingJournal


def constant(verdict: TurnJudgement) -> Callable[[JudgeWindow], TurnJudgement]:
    def judge(window: JudgeWindow) -> TurnJudgement:
        del window
        return verdict

    return judge


async def test_a_finished_reply_judgement_is_ready_to_answer(journal: RecordingJournal) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(
            twin_names=["Rani"], judge=ScriptedJudge(lambda _window: judged("reply"))
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    loop.actor.bind(FakeReplyAudio())

    assert await loop.actor.ready_to_answer("Rani, when is the beta?") is True
    await loop.actor.close()


async def test_an_unfinished_or_silent_judgement_is_not_ready(journal: RecordingJournal) -> None:
    for verdict in (judged("reply", finished=False), judged("stay_silent")):
        loop = build_meeting_turns(
            FakeResponder(),
            interaction=TurnInteraction(
                twin_names=["Rani"], judge=ScriptedJudge(constant(verdict))
            ),
            diagnostics=Diagnostics(journal=journal),
        )
        loop.actor.bind(FakeReplyAudio())

        assert await loop.actor.ready_to_answer("Rani, so about the") is False
        await loop.actor.close()


async def test_without_a_judge_nothing_is_ready(journal: RecordingJournal) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(twin_names=["Rani"]),
        diagnostics=Diagnostics(journal=journal),
    )
    loop.actor.bind(FakeReplyAudio())

    assert await loop.actor.ready_to_answer("Rani, when is the beta?") is False
    await loop.actor.close()


QUESTION = "Rani, when is the beta?"
MORE = "Rani, when is the beta and who runs the QA for it"


def early_loop(
    journal: RecordingJournal,
    responder: FakeResponder,
    *,
    audio: FakeReplyAudio | None = None,
    prosody_expected: bool = False,
    judge: ScriptedJudge | None = None,
) -> tuple[MeetingTurns, FakeReplyAudio]:
    loop = build_meeting_turns(
        responder,
        interaction=TurnInteraction(
            twin_names=["Rani"],
            judge=judge or ScriptedJudge(lambda _window: judged("reply")),
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = audio or FakeReplyAudio()
    loop.actor.bind(audio)
    counter = iter(range(100))
    loop.actor.configure_early(
        EarlyOptions(
            hold_seconds=0.0,
            build_event=lambda text: event(f"early-{next(counter)}", text),
            prosody_expected=prosody_expected,
            prosody_wait_seconds=0.05,
        )
    )
    return loop, audio


class GatedSecondResponder(FakeResponder):
    def __init__(self) -> None:
        super().__init__()
        self.second_started = asyncio.Event()
        self.second_gate = asyncio.Event()

    @override
    async def respond(
        self, events: Sequence[TranscriptEvent], on_tool_start: Callable[[], None]
    ) -> SpokenChunk:
        if any("second" in item.text for item in events):
            self.second_started.set()
            await self.second_gate.wait()
            return SpokenChunk(text="Second answer.", language=DEFAULTS.speech.language)
        return await super().respond(events, on_tool_start)


async def test_a_finished_question_starts_the_turn_at_silence(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())

    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    assert journal.events("early_turn_started")
    await loop.actor.close()


async def test_the_final_of_an_early_turn_does_not_start_a_second_turn(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    absorbed = await loop.actor.settle_early(event("final-1", QUESTION))

    assert absorbed is True
    [verified] = journal.events("early_turn_verified")
    assert (verified["transcript_id"], verified["early_transcript_id"]) == ("final-1", "early-0")
    assert audio.spoken == [QUESTION]
    await loop.actor.close()


async def test_speaking_on_after_the_start_withdraws_the_early_turn(
    journal: RecordingJournal,
) -> None:
    responder = FakeResponder(asyncio.Event())
    loop, audio = early_loop(journal, responder)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.note_interim(MORE, history_seq=None)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == []
    assert journal.events("early_turn_cancelled")[0]["reason"] == "speech_resumed"
    assert [row["reason"] for row in journal.events("agent_cancelled")] == ["speech_resumed"]
    assert await loop.actor.settle_early(event("final-1", MORE)) is False
    await loop.actor.close()


async def test_a_resumed_line_does_not_withdraw_a_later_turn(journal: RecordingJournal) -> None:
    responder = GatedSecondResponder()
    loop, audio = early_loop(journal, responder)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    await loop.actor.receive_final(event("t2", "Rani, second question?"))
    assert await asyncio.wait_for(responder.second_started.wait(), 2)
    await loop.actor.note_interim(MORE, history_seq=None)
    responder.second_gate.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert journal.events("early_turn_cancelled")
    assert journal.events("agent_cancelled") == []
    assert audio.spoken == [QUESTION, "Second answer."]
    await loop.actor.close()


class FirstBlockingAudio(FakeReplyAudio):
    def __init__(self) -> None:
        super().__init__()
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    @override
    async def speak(
        self,
        text: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> None:
        if text == "Rani, first?":
            self.speaking = True
            self.entered.set()
            await self.release.wait()
            self.speaking = False
        await super().speak(
            text, sentence_index=sentence_index, transcript_id=transcript_id, language=language
        )


async def test_a_resumed_line_withdraws_a_queued_early_turn(journal: RecordingJournal) -> None:
    audio = FirstBlockingAudio()
    loop, _bound = early_loop(journal, FakeResponder(), audio=audio)
    await loop.actor.receive_final(event("t1", "Rani, first?"))
    assert await asyncio.wait_for(audio.entered.wait(), 2)

    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    for _ in range(200):
        if loop.actor.queue.pending:
            break
        await asyncio.sleep(0)
    assert loop.actor.queue.pending
    assert journal.events("early_turn_started")

    await loop.actor.note_interim(MORE, history_seq=None)
    audio.release.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert journal.events("early_turn_cancelled")[0]["reason"] == "speech_resumed"
    assert audio.spoken == []
    await loop.actor.close()


async def test_a_declined_early_commit_is_journaled_with_its_reason(
    journal: RecordingJournal,
) -> None:
    cases = (
        (judged("reply", finished=False), "judge_unfinished"),
        (judged("stay_silent"), "judge_not_admitted"),
    )
    for verdict, reason in cases:
        loop = build_meeting_turns(
            FakeResponder(),
            interaction=TurnInteraction(
                twin_names=["Rani"], judge=ScriptedJudge(constant(verdict))
            ),
            diagnostics=Diagnostics(journal=journal),
        )
        loop.actor.bind(FakeReplyAudio())
        loop.actor.configure_early(
            EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
        )

        await loop.actor.note_interim("Rani, so about the", history_seq=None)
        loop.actor.note_speech(active=False)
        await asyncio.wait_for(loop.actor.wait_idle(), 2)

        [declined] = journal.events("early_turn_declined")
        assert declined["reason"] == reason
        assert journal.events("early_turn_started") == []
        journal.lines.clear()
        await loop.actor.close()


async def test_a_hold_without_a_judge_is_journaled_as_declined(
    journal: RecordingJournal,
) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(twin_names=["Rani"]),
        diagnostics=Diagnostics(journal=journal),
    )
    loop.actor.bind(FakeReplyAudio())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )

    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "no_judge"
    await loop.actor.close()


async def test_a_final_that_beats_the_hold_is_journaled_as_declined(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=60.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0)

    absorbed = await loop.actor.settle_early(event("final-1", QUESTION))

    assert absorbed is False
    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "final_first"
    assert audio.spoken == []
    await loop.actor.close()


async def test_speech_resuming_during_the_hold_is_journaled_as_superseded(
    journal: RecordingJournal,
) -> None:
    loop, _audio = early_loop(journal, FakeResponder())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=60.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0)

    loop.actor.note_speech(active=True)

    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "superseded"
    await loop.actor.close()


async def test_an_interim_arriving_after_the_stop_still_commits(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.05, build_event=lambda text: event("early-0", text))
    )

    loop.actor.note_speech(active=False)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    assert journal.events("early_turn_started")
    assert journal.events("early_turn_declined") == []
    await loop.actor.close()


async def test_text_growth_during_the_hold_restarts_stability_and_commits_the_grown_text(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.08, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0.03)

    await loop.actor.note_interim(MORE, history_seq=None)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [MORE]
    assert journal.events("early_turn_started")
    assert journal.events("early_turn_declined") == []
    await loop.actor.close()


async def _until_hold_requests(requests: list[float], count: int) -> None:
    for _ in range(100):
        if len(requests) >= count:
            return
        await asyncio.sleep(0)
    raise AssertionError(f"hold requested {len(requests)} times, expected {count}")


def _gated_hold() -> tuple[asyncio.Event, list[float], Callable[[float], Awaitable[None]]]:
    released = asyncio.Event()
    requests: list[float] = []

    async def gated_sleep(seconds: float) -> None:
        requests.append(seconds)
        await released.wait()

    return released, requests, gated_sleep


async def test_a_repeated_interim_does_not_restart_the_hold(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    released, requests, gated_sleep = _gated_hold()
    loop.actor.configure_early(
        EarlyOptions(
            hold_seconds=0.2,
            build_event=lambda text: event("early-0", text),
            hold_sleep=gated_sleep,
        )
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await _until_hold_requests(requests, 1)

    await loop.actor.note_interim(QUESTION, history_seq=None)
    for _ in range(5):
        await asyncio.sleep(0)

    assert requests == [0.2]
    assert audio.spoken == []
    released.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    assert audio.spoken == [QUESTION]
    await loop.actor.close()


async def test_a_changed_interim_restarts_the_hold(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    released, requests, gated_sleep = _gated_hold()
    loop.actor.configure_early(
        EarlyOptions(
            hold_seconds=0.2,
            build_event=lambda text: event("early-0", text),
            hold_sleep=gated_sleep,
        )
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await _until_hold_requests(requests, 1)

    await loop.actor.note_interim(MORE, history_seq=None)
    await _until_hold_requests(requests, 2)

    assert requests == [0.2, 0.2]
    assert audio.spoken == []
    released.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    assert audio.spoken == [MORE]
    await loop.actor.close()


async def test_text_growth_while_the_judge_runs_commits_the_grown_text_once(
    journal: RecordingJournal,
) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(
            twin_names=["Rani"],
            judge=ScriptedJudge(lambda _window: judged("reply"), delay=0.15),
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = FakeReplyAudio()
    loop.actor.bind(audio)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0.03)

    await loop.actor.note_interim(MORE, history_seq=None)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [MORE]
    assert len(journal.events("early_turn_started")) == 1
    assert journal.events("early_turn_declined") == []
    await loop.actor.close()


async def test_a_duplicate_stop_does_not_decline_the_same_text_twice(
    journal: RecordingJournal,
) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(
            twin_names=["Rani"], judge=ScriptedJudge(lambda _window: judged("stay_silent"))
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    loop.actor.bind(FakeReplyAudio())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert len(journal.events("early_turn_declined")) == 1
    await loop.actor.close()


async def test_an_unfinished_line_waits_for_the_final(journal: RecordingJournal) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(
            twin_names=["Rani"], judge=ScriptedJudge(lambda _window: judged("stay_silent"))
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = FakeReplyAudio()
    loop.actor.bind(audio)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )

    await loop.actor.note_interim("Rani, so about the", history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == []
    assert await loop.actor.settle_early(event("final-1", "Rani, so about the beta?")) is False
    await loop.actor.close()


async def test_a_final_that_says_much_more_withdraws_the_early_turn(
    journal: RecordingJournal,
) -> None:
    responder = FakeResponder(asyncio.Event())
    loop, audio = early_loop(journal, responder)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)

    absorbed = await loop.actor.settle_early(
        event("final-1", "Rani, when is the beta and who is running QA this time")
    )
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert absorbed is False
    assert journal.events("early_turn_cancelled")[0]["reason"] == "final_says_more"
    assert audio.spoken == []
    await loop.actor.close()


async def test_the_next_speaker_does_not_withdraw_the_early_turn(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    await loop.actor.note_interim("Budi, can you share the deck", history_seq=None)

    assert journal.events("early_turn_cancelled") == []
    assert audio.spoken == [QUESTION]
    await loop.actor.close()


async def test_the_commit_reuses_the_judgement_already_made_for_the_interim(
    journal: RecordingJournal,
) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"))
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(twin_names=["Rani"], judge=judge),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = FakeReplyAudio()
    loop.actor.bind(audio)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await asyncio.sleep(0.05)
    calls = len(judge.windows)
    assert calls >= 1

    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    assert len(judge.windows) == calls
    await loop.actor.close()


async def test_interims_during_speech_do_not_start_judgements(
    journal: RecordingJournal,
) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"))
    loop, _audio = early_loop(journal, FakeResponder(), judge=judge)
    loop.actor.note_speech(active=True)
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await asyncio.sleep(0.05)

    assert judge.windows == []

    loop.actor.note_speech(active=False)
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await asyncio.sleep(0.05)

    assert len(judge.windows) == 1
    await loop.actor.close()


async def test_a_commit_after_speech_uses_the_arm_judgement_only(
    journal: RecordingJournal,
) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.05)
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    loop.actor.note_speech(active=True)
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    assert audio.spoken == [QUESTION]
    assert len(judge.windows) == 1
    await loop.actor.close()


async def test_an_appended_revision_reuses_the_armed_judgement(
    journal: RecordingJournal,
) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.3)
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    await loop.actor.note_interim("Rani, when is the beta launch", history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    assert audio.spoken == [QUESTION]
    assert [window.latest.text for window in judge.windows] == [QUESTION]
    await loop.actor.close()


async def test_a_declined_arm_judges_the_appended_text_next(
    journal: RecordingJournal,
) -> None:
    def verdict(window: JudgeWindow) -> TurnJudgement:
        if len(window.latest.text.split()) < 6:
            return judged("reply", finished=False)
        return judged("reply")

    judge = ScriptedJudge(verdict, delay=0.3)
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    await asyncio.sleep(0.05)
    await loop.actor.note_interim("Rani, when is the beta launch", history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    assert audio.spoken == ["Rani, when is the beta launch"]
    assert len(judge.windows) == 2
    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "judge_unfinished"
    await loop.actor.close()


async def test_a_trailing_revision_of_the_answered_line_keeps_the_answer(
    journal: RecordingJournal,
) -> None:
    gate = asyncio.Event()
    responder = FakeResponder(gate=gate)
    loop, audio = early_loop(journal, responder)
    loop.actor.configure_barge_in(enabled=True)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.handle_interim("Rani, when is the beta start", history_seq=None)
    await asyncio.sleep(0.1)

    assert not responder.cancelled.is_set()
    gate.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 3)
    assert audio.spoken == [QUESTION]
    await loop.actor.close()


async def test_a_long_amendment_of_the_answered_line_still_takes_the_floor(
    journal: RecordingJournal,
) -> None:
    gate = asyncio.Event()
    responder = FakeResponder(gate=gate)
    loop, _audio = early_loop(journal, responder)
    loop.actor.configure_barge_in(enabled=True)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.handle_interim(
        "Rani, when is the beta and who runs the QA for it", history_seq=None
    )
    await asyncio.sleep(0.1)

    assert responder.cancelled.is_set()
    gate.set()
    await loop.actor.close()


async def test_a_new_line_still_takes_the_floor_from_an_answer_in_flight(
    journal: RecordingJournal,
) -> None:
    gate = asyncio.Event()
    responder = FakeResponder(gate=gate)
    loop, _audio = early_loop(journal, responder)
    loop.actor.configure_barge_in(enabled=True)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.handle_interim(
        "Rani, forget that, what about the budget instead", history_seq=None
    )
    await asyncio.sleep(0.1)

    assert responder.cancelled.is_set()
    gate.set()
    await loop.actor.close()


async def test_a_changed_line_asks_the_judge_again_instead_of_reusing(
    journal: RecordingJournal,
) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"))
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(twin_names=["Rani"], judge=judge),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = FakeReplyAudio()
    loop.actor.bind(audio)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await asyncio.sleep(0.05)
    calls = len(judge.windows)

    await loop.actor.note_interim(MORE, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [MORE]
    assert len(judge.windows) > calls
    await loop.actor.close()


async def test_the_judge_starts_when_the_hold_arms(journal: RecordingJournal) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"), delay=0.5)
    loop, _audio = early_loop(journal, FakeResponder(), judge=judge)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=5.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)

    for _ in range(50):
        if judge.windows:
            break
        await asyncio.sleep(0.01)

    assert [window.latest.text for window in judge.windows] == [QUESTION]
    await loop.actor.close()


class TimingJudge(ScriptedJudge):
    def __init__(self, *, delay: float = 0.0, fail: BaseException | None = None) -> None:
        super().__init__(lambda _window: judged("reply"), delay=delay, fail=fail)
        self.started_at: list[float] = []

    @override
    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        self.started_at.append(asyncio.get_running_loop().time())
        return await super().judge(window)


async def test_the_commit_waits_only_for_the_judgement_started_at_arm(
    journal: RecordingJournal,
) -> None:
    judge = TimingJudge(delay=0.5)
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.4, build_event=lambda text: event("early-0", text))
    )
    armed_at = asyncio.get_running_loop().time()
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    assert audio.spoken == [QUESTION]
    assert len(judge.windows) == 1
    assert judge.started_at[0] - armed_at < 0.2
    await loop.actor.close()


async def test_a_resumed_arm_shares_one_judgement_with_the_next_stop(
    journal: RecordingJournal,
) -> None:
    judge = TimingJudge(delay=0.3)
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.1, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0.05)
    loop.actor.note_speech(active=True)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    assert audio.spoken == [QUESTION]
    assert len(judge.windows) == 1
    await loop.actor.close()


async def test_a_judge_failure_at_arm_declines_once(journal: RecordingJournal) -> None:
    judge = TimingJudge(fail=RuntimeError("judge down"))
    loop, audio = early_loop(journal, FakeResponder(), judge=judge)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 3)

    loop.actor.note_speech(active=False)
    await asyncio.sleep(0.05)

    assert audio.spoken == []
    assert len(judge.windows) == 1
    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "judge_failed"
    await loop.actor.close()


async def test_incomplete_prosody_blocks_the_commit(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    loop.actor.note_turn_end(probability=0.2)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == []
    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "prosody_incomplete"
    await loop.actor.close()


async def test_a_score_arriving_during_speech_is_ignored(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=True)
    loop.actor.note_turn_end(probability=0.1)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    await loop.actor.close()


async def test_a_consumed_score_does_not_gate_the_next_utterance(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    loop.actor.note_turn_end(probability=0.1)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    assert audio.spoken == []

    loop.actor.note_speech(active=True)
    await loop.actor.note_interim("Rani, and the timeline?", history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == ["Rani, and the timeline?"]
    await loop.actor.close()


async def test_readiness_waits_briefly_for_a_pending_score(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder(), prosody_expected=True)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)

    async def late_score() -> None:
        await asyncio.sleep(0.01)
        loop.actor.note_turn_end(probability=0.1)

    task = asyncio.create_task(late_score())
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    await task

    assert audio.spoken == []
    [declined] = journal.events("early_turn_declined")
    assert declined["reason"] == "prosody_incomplete"
    await loop.actor.close()


async def test_complete_prosody_lets_the_commit_through(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    loop.actor.note_turn_end(probability=0.9)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    assert journal.events("early_turn_declined") == []
    await loop.actor.close()


async def test_speech_before_the_hold_ends_starts_nothing(journal: RecordingJournal) -> None:
    loop = build_meeting_turns(
        FakeResponder(),
        interaction=TurnInteraction(
            twin_names=["Rani"],
            judge=ScriptedJudge(lambda _window: judged("reply"), delay=0.05),
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    audio = FakeReplyAudio()
    loop.actor.bind(audio)
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=0.0, build_event=lambda text: event("early-0", text))
    )

    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0)
    loop.actor.note_speech(active=True)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == []
    assert journal.events("early_turn_started") == []
    await loop.actor.close()


async def test_close_cancels_a_pending_early_hold(journal: RecordingJournal) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    loop.actor.configure_early(
        EarlyOptions(hold_seconds=60.0, build_event=lambda text: event("early-0", text))
    )
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.sleep(0)

    await loop.actor.close()
    await asyncio.sleep(0)

    assert audio.spoken == []
    assert journal.events("early_turn_started") == []


def test_saying_more_means_the_line_grew_from_the_same_words() -> None:
    assert says_more("Rani, when is the beta and the launch", QUESTION)
    assert not says_more("Budi, can you share the deck", QUESTION)
    assert not says_more(QUESTION, QUESTION)


async def test_a_verified_early_turn_settles_its_gate_as_kept(journal: RecordingJournal) -> None:
    held = asyncio.Event()
    responder = FakeResponder(held)
    loop, _ = early_loop(journal, responder)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)
    gate = loop.actor.early_commit
    assert gate is not None
    assert not gate.settled.is_set()

    assert await loop.actor.settle_early(event("final-1", QUESTION)) is True

    assert gate.settled.is_set()
    assert gate.resumed is False
    held.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    await loop.actor.close()


async def test_a_withdrawn_early_turn_settles_its_gate_as_resumed(
    journal: RecordingJournal,
) -> None:
    responder = FakeResponder(asyncio.Event())
    loop, _ = early_loop(journal, responder)
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)
    gate = loop.actor.early_commit
    assert gate is not None

    await loop.actor.note_interim(MORE, history_seq=None)

    assert gate.settled.is_set()
    assert gate.resumed is True
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    await loop.actor.close()


SEND = "Rani, please send the beta launch date in the meeting"
SEND_IN_CHAT = "Rani, please send the beta launch date in the meeting chat."


async def test_a_withdrawn_early_turn_leaves_its_final_continuation_to_be_answered(
    journal: RecordingJournal,
) -> None:
    responder = FakeResponder(asyncio.Event())
    loop, audio = early_loop(journal, responder)
    await loop.actor.note_interim(SEND, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.note_interim(SEND_IN_CHAT, history_seq=None)
    final = event("final-1", SEND_IN_CHAT)
    assert await loop.actor.settle_early(final) is False
    await loop.actor.receive_final(final)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert [row["reason"] for row in journal.events("early_turn_cancelled")] == ["speech_resumed"]
    assert [row["reason"] for row in journal.events("transcript_suppressed")] == []
    assert [call[-1].id for call in responder.calls] == ["early-0", "final-1"]
    assert audio.spoken == [SEND_IN_CHAT]
    await loop.actor.close()


class SentChat:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []

    async def run(
        self, spec: CommandSpec, *, plan_id: str, ordinal: int, actor: str
    ) -> CommandOutcome:
        del actor
        self.sent.append((plan_id, spec.text))
        return CommandOutcome(f"{plan_id}:{ordinal}", spec.kind, "effect_observed")

    def withdraw(self, plan_id: str) -> tuple[CommandOutcome, ...]:
        del plan_id
        return ()


def chat_planning() -> TurnPlanning:
    def planning(event: TranscriptEvent, reading: Reading, channel: Channel) -> PlannedTurn:
        authorization = authorize(
            intent_of(reading),
            actor=Actor("participant", event.participant_id),
            channel=channel,
            grant=Grant(frozenset({"meet_chat"})),
        )
        plan = plan_turn(authorization, channel=channel, plan_id=f"plan-{event.id}")
        return PlannedTurn(plan, actor=event.participant_id)

    return planning


def chat_loop(
    journal: RecordingJournal,
    responder: FakeResponder,
    chat: SentChat,
) -> MeetingTurns:
    loop = build_meeting_turns(
        responder,
        interaction=TurnInteraction(
            twin_names=["Rani"],
            judge=ScriptedJudge(lambda _window: judged("reply", requests_chat=True)),
            commands=chat,
            planning=chat_planning(),
        ),
        diagnostics=Diagnostics(journal=journal),
    )
    loop.actor.bind(FakeReplyAudio())
    counter = iter(range(100))
    loop.actor.configure_early(
        EarlyOptions(
            hold_seconds=0.0, build_event=lambda text: event(f"early-{next(counter)}", text)
        )
    )
    return loop


async def answer_final(loop: MeetingTurns, final: TranscriptEvent) -> None:
    if not await loop.actor.settle_early(final):
        await loop.actor.receive_final(final)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)


async def test_a_chat_request_withdrawn_after_admission_is_sent_once_for_its_final(
    journal: RecordingJournal,
) -> None:
    responder, chat = FakeResponder(asyncio.Event()), SentChat()
    loop = chat_loop(journal, responder, chat)
    await loop.actor.note_interim(SEND, history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.started.wait(), 2)

    await loop.actor.note_interim(SEND_IN_CHAT, history_seq=None)
    await answer_final(loop, event("final-1", SEND_IN_CHAT))

    assert [row["reason"] for row in journal.events("early_turn_cancelled")] == ["speech_resumed"]
    assert [plan for plan, _text in chat.sent] == ["plan-final-1"]
    await loop.actor.close()


class ResumingJournal(RecordingJournal):
    def __init__(self, resume: Callable[[], None]) -> None:
        self.lines = []
        self._resume = resume
        Journal.__init__(self, "meeting-1", emit=self._resume_on_start)

    def _resume_on_start(self, line: str) -> None:
        self.lines.append(line)
        if json.loads(line)["event"] == "early_turn_started":
            self._resume()


async def test_a_chat_request_withdrawn_before_its_reply_starts_is_sent_once_for_its_final() -> (
    None
):
    resumed: list[asyncio.Task[None]] = []
    journal = ResumingJournal(
        lambda: resumed.append(
            asyncio.ensure_future(loop.actor.note_interim(SEND_IN_CHAT, history_seq=None))
        )
    )
    chat = SentChat()
    loop = chat_loop(journal, FakeResponder(), chat)
    await loop.actor.note_interim(SEND, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    await asyncio.gather(*resumed)

    await answer_final(loop, event("final-1", SEND_IN_CHAT))

    assert [row["reason"] for row in journal.events("early_turn_cancelled")] == ["speech_resumed"]
    assert [row["reason"] for row in journal.events("transcript_suppressed")] == []
    assert [plan for plan, _text in chat.sent] == ["plan-final-1"]
    await loop.actor.close()
    journal.close()


async def test_a_verified_early_turn_is_answered_once_and_its_echo_stays_suppressed(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert await loop.actor.settle_early(event("final-1", QUESTION)) is True
    await loop.actor.receive_final(event("final-2", f"{QUESTION} please"))
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert audio.spoken == [QUESTION]
    assert [row["reason"] for row in journal.events("transcript_suppressed")] == [
        "overlap_duplicate"
    ]
    await loop.actor.close()


async def test_another_speaker_continuing_an_answered_line_is_a_turn_of_its_own(
    journal: RecordingJournal,
) -> None:
    loop, audio = early_loop(journal, FakeResponder())
    await loop.actor.note_interim(QUESTION, history_seq=None)
    loop.actor.note_speech(active=False)
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    assert await loop.actor.settle_early(event("final-1", QUESTION)) is True

    await loop.actor.receive_final(
        event("final-2", f"{QUESTION} please", participant_id="speaker-b")
    )
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert journal.events("transcript_suppressed") == []
    assert audio.spoken == [QUESTION, f"{QUESTION} please"]
    await loop.actor.close()


async def test_a_withdrawn_early_turn_keeps_the_earlier_answer_deduplicated(
    journal: RecordingJournal,
) -> None:
    responder = GatedSecondResponder()
    loop, audio = early_loop(journal, responder)
    await loop.actor.receive_final(event("t1", "Rani, what is the plan for the beta launch"))
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    await loop.actor.note_interim("Rani, second question about the", history_seq=None)
    loop.actor.note_speech(active=False)
    assert await asyncio.wait_for(responder.second_started.wait(), 2)
    await loop.actor.note_interim("Rani, second question about the launch", history_seq=None)
    responder.second_gate.set()
    await asyncio.wait_for(loop.actor.wait_idle(), 2)
    await loop.actor.receive_final(
        event("t1-echo", "Rani, what is the plan for the beta launch again")
    )
    await asyncio.wait_for(loop.actor.wait_idle(), 2)

    assert [row["reason"] for row in journal.events("transcript_suppressed")] == [
        "overlap_duplicate"
    ]
    assert audio.spoken[0] == "Rani, what is the plan for the beta launch"
    await loop.actor.close()


CHANGED = "Rani, please send the beta launch date in the meeting chat and add who owns QA."
CONFIRMED = "rani, please send the beta launch date in the meeting."
WITHDRAWN = "Rani, please send the beta launch date in the meeting chat. No, wait, don't send it."
NEGATED = "Rani, please send the beta launch date in the meeting chat. Actually never mind."
AGAIN = "Rani, could you post the beta date to the chat once more?"


class GatedMeet:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.sent: list[str] = []
        self.dispatched = asyncio.Event()
        self.release_dispatch = asyncio.Event()
        self.release_dispatch.set()
        self.counting = asyncio.Event()
        self.release_count = asyncio.Event()
        self.release_count.set()
        self.lost_after_enter = False

    async def send_chat(self, _page: object, text: str, *_args: object) -> MeetActionResult:
        self.calls.append(text)
        self.dispatched.set()
        await self.release_dispatch.wait()
        if self.lost_after_enter:
            raise RuntimeError("page lost after enter")
        self.sent.append(text)
        return MeetActionResult("succeeded", "ok")

    async def count_chat_echoes(self, _page: object, text: str, *_args: object) -> int:
        if not self.counting.is_set():
            self.counting.set()
            await self.release_count.wait()
        return self.sent.count(text)


class StillClock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds


def requested(window: JudgeWindow) -> TurnJudgement:
    if "never mind" in window.latest.text:
        return judged("reply")
    if "Budi" in window.latest.text:
        return judged("stay_silent")
    return judged("reply", requests_chat=True)


class EffectHarness:
    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        chat_per_minute: int = 5,
        responder: FakeResponder | None = None,
    ) -> None:
        self.journal = RecordingJournal("meeting-9")
        self.meet = GatedMeet()
        for name in ("send_chat", "count_chat_echoes"):
            monkeypatch.setattr(runner_module, name, getattr(self.meet, name))
        kernel = KernelPort.for_meeting("meeting-9")
        kernel.call_state("in_call")
        kernel.drain()
        self.runner = CommandRunner(
            tmp_path / "meeting-9" / "record.jsonl",
            meeting_id="meeting-9",
            kernel=kernel,
            chat_per_minute=chat_per_minute,
            journal=self.journal,
        )
        clock = StillClock()
        self.runner.bind_page(
            cast(Page, object()), sleep=clock.sleep, monotonic=clock.monotonic, stop=asyncio.Event()
        )
        self.responder = responder or FakeResponder()
        self.audio = FakeReplyAudio()
        self.loop = build_meeting_turns(
            self.responder,
            interaction=TurnInteraction(
                twin_names=["Rani"],
                judge=ScriptedJudge(requested),
                commands=self.runner,
                planning=chat_planning(),
            ),
            diagnostics=Diagnostics(journal=self.journal),
        )
        self.loop.actor.bind(self.audio)
        counter = iter(range(100))
        self.loop.actor.configure_early(
            EarlyOptions(
                hold_seconds=0.0, build_event=lambda text: event(f"early-{next(counter)}", text)
            )
        )

    async def commit_early(self, text: str = SEND) -> None:
        await self.loop.actor.note_interim(text, history_seq=None)
        self.loop.actor.note_speech(active=False)

    async def resume(self) -> None:
        await self.loop.actor.note_interim(SEND_IN_CHAT, history_seq=None)

    async def final(self, transcript_id: str, text: str) -> None:
        await answer_final(self.loop, event(transcript_id, text))

    async def settle(self) -> None:
        self.meet.release_dispatch.set()
        self.meet.release_count.set()
        await self.runner.close()
        await asyncio.wait_for(self.loop.actor.wait_idle(), 2)
        await self.loop.actor.close()

    def states(self) -> list[str]:
        return [row["state"] for row in self.journal.events("meet_action_finished")] + [
            row["state"]
            for row in (
                *self.journal.events("meet_action_failed"),
                *self.journal.events("meet_action_rejected"),
            )
        ]

    def dropped(self) -> list[str]:
        return [row["reason"] for row in self.journal.events("chat_reply_dropped")]


async def test_a_turn_withdrawn_before_dispatch_sends_nothing_and_its_final_sends_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_count.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.counting.wait(), 2)

    await harness.resume()
    harness.meet.release_count.set()
    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert [row["reason"] for row in harness.journal.events("meet_action_rejected")] == [
        "turn_withdrawn"
    ]
    assert harness.states() == ["effect_observed", "cancelled_before_boundary"]
    assert harness.dropped() == []


async def test_a_turn_withdrawn_mid_dispatch_is_not_dispatched_again_for_its_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    [cancelled] = harness.journal.events("early_turn_cancelled")
    assert len(cancelled["dispatched"]) == 1
    assert len(harness.meet.calls) == 1
    assert harness.dropped() == ["already_dispatched"]
    assert (
        harness.journal.events("chat_reply_dropped")[0]["action_id"] == cancelled["dispatched"][0]
    )


async def test_an_effect_finishing_after_its_turn_is_cancelled_is_observed_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    harness.meet.release_dispatch.set()
    await harness.runner.close()
    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    names = [row["event"] for row in harness.journal.events()]
    assert names.index("agent_cancelled") < names.index("meet_action_finished")
    assert harness.states() == ["effect_observed"]
    assert len(harness.meet.sent) == 1


async def test_an_unknown_effect_is_never_retried_for_the_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    harness.meet.lost_after_enter = True
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.states() == ["unknown"]
    assert harness.dropped() == ["already_dispatched"]


async def test_a_final_that_confirms_the_dispatched_chat_sends_nothing_more(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    assert harness.meet.sent == harness.meet.calls
    assert len(harness.meet.sent) == 1
    assert [row["transcript_id"] for row in harness.journal.events("policy_decided")] == [
        "early-0",
        "final-1",
    ]


async def test_a_final_that_changes_the_chat_neither_resends_nor_claims_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    await harness.final("final-1", CHANGED)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.dropped() == ["already_dispatched"]
    assert harness.audio.spoken == [CHAT_ALREADY_SENT_LINES["en"]]


async def test_a_final_that_takes_the_request_back_is_told_the_chat_may_be_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)

    await harness.resume()
    await harness.final("final-1", NEGATED)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    replied = harness.responder.calls[-1][-1]
    assert replied.id == "final-1"
    assert "not sure it went through" in replied.text


async def test_a_verified_early_chat_is_sent_once_for_its_final(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await harness.commit_early(SEND_IN_CHAT)
    await asyncio.wait_for(harness.loop.actor.wait_idle(), 2)

    await harness.final("final-1", SEND_IN_CHAT)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.journal.events("early_turn_verified")
    assert harness.dropped() == []


async def test_a_later_independent_chat_request_is_still_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)
    await harness.resume()
    await harness.final("final-1", SEND_IN_CHAT)
    harness.meet.release_dispatch.set()

    await harness.final("final-2", AGAIN)
    await harness.settle()

    assert len(harness.meet.calls) == 2
    assert harness.dropped() == ["already_dispatched"]


async def dispatched_then_resumed(harness: EffectHarness) -> None:
    harness.meet.release_dispatch.clear()
    await harness.commit_early()
    await asyncio.wait_for(harness.meet.dispatched.wait(), 2)
    await harness.resume()


async def test_a_final_that_withdraws_the_request_hears_that_the_chat_had_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)

    await harness.final("final-1", WITHDRAWN)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.audio.spoken == [CHAT_ALREADY_SENT_LINES["en"]]


async def test_a_changed_final_after_an_unknown_effect_claims_neither_success_nor_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.lost_after_enter = True
    await dispatched_then_resumed(harness)

    await harness.final("final-1", CHANGED)
    await harness.settle()

    assert harness.states() == ["unknown"]
    assert len(harness.meet.calls) == 1
    assert harness.audio.spoken == [CHAT_ALREADY_SENT_LINES["en"]]
    [dropped] = harness.journal.events("chat_reply_dropped")
    assert dropped["state"] == "dispatching"


async def test_an_unknown_effect_with_a_confirming_final_stays_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    harness.meet.lost_after_enter = True
    await dispatched_then_resumed(harness)

    await harness.final("final-1", CONFIRMED)
    await harness.settle()

    assert harness.states() == ["unknown"]
    assert harness.audio.spoken == []


async def test_an_effect_stays_bound_to_its_final_however_many_others_are_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch, chat_per_minute=50)
    actor = harness.loop.actor
    for index in range(12):
        harness.meet.dispatched.clear()
        harness.meet.release_dispatch.clear()
        await harness.commit_early(f"Rani, please send note {index} to the")
        await asyncio.wait_for(harness.meet.dispatched.wait(), 2)
        await actor.note_interim(f"Rani, please send note {index} to the chat", history_seq=None)
        assert await actor.settle_early(event(f"final-{index}", f"note {index}")) is False
        harness.meet.release_dispatch.set()
        await asyncio.wait_for(actor.wait_idle(), 2)

    first = actor.take_bound_effects(["final-0"])
    rest = actor.take_bound_effects([f"final-{index}" for index in range(1, 12)])
    await harness.settle()

    assert [len(bound.dispatched) for bound in first.values()] == [1]
    assert first["final-0"].early_transcript_id == "early-0"
    assert len(rest) == 11


async def test_a_final_that_is_never_answered_releases_its_bound_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)
    final = event("final-1", SEND_IN_CHAT)
    assert await harness.loop.actor.settle_early(final) is False
    await harness.loop.actor.pause()

    await harness.loop.actor.receive_final(final)

    assert harness.loop.actor.take_bound_effects(["final-1"]) == {}
    await harness.settle()


async def test_a_bound_effect_is_released_when_the_turns_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)
    assert await harness.loop.actor.settle_early(event("final-1", SEND_IN_CHAT)) is False

    await harness.settle()

    assert harness.loop.actor.take_bound_effects(["final-1"]) == {}


async def test_a_final_the_judge_leaves_unanswered_releases_its_bound_effect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)
    final = event("final-1", f"{SEND_IN_CHAT} Budi, you take the rest.")
    assert await harness.loop.actor.settle_early(final) is False

    await harness.loop.actor.receive_final(final)

    assert harness.loop.actor.take_bound_effects(["final-1"]) == {}
    assert len(harness.meet.calls) == 1
    await harness.settle()


@pytest.mark.parametrize(
    "said",
    [
        f"{SEND_IN_CHAT} Don't.",
        f"{SEND_IN_CHAT} Not today.",
        f"{SEND_IN_CHAT} Tomorrow.",
        SEND_IN_CHAT,
    ],
    ids=["dont", "not_today", "tomorrow", "finishing_the_sentence"],
)
async def test_any_final_but_the_exact_committed_words_is_acknowledged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, said: str
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)

    await harness.final("final-1", said)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.audio.spoken == [CHAT_ALREADY_SENT_LINES["en"]]


async def test_a_final_with_exactly_the_committed_words_is_a_silent_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)
    actor = harness.loop.actor

    final = event("final-1", CONFIRMED)
    assert await actor.settle_early(final) is False
    await actor.receive_final(final)
    await harness.settle()

    assert len(harness.meet.calls) == 1
    assert harness.audio.spoken == []
    assert [row["revised"] for row in harness.journal.events("early_effects_bound")] == [False]


async def test_another_participants_final_inherits_no_dispatched_chat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    harness = EffectHarness(tmp_path, monkeypatch)
    await dispatched_then_resumed(harness)

    other = event("final-1", SEND_IN_CHAT, participant_id="speaker-b")
    assert await harness.loop.actor.settle_early(other) is False
    harness.meet.release_dispatch.set()
    await harness.loop.actor.receive_final(other)
    await asyncio.wait_for(harness.loop.actor.wait_idle(), 2)
    await harness.settle()

    assert [row["reason"] for row in harness.journal.events("early_effects_dropped")] == [
        "other_participant"
    ]
    assert harness.dropped() == []
    assert len(harness.meet.calls) == 2


async def test_an_eager_interim_is_journaled_once(journal: RecordingJournal) -> None:
    judge = ScriptedJudge(lambda _window: judged("reply"))
    loop, _audio = early_loop(journal, FakeResponder(), judge=judge)

    await loop.actor.handle_interim(QUESTION, history_seq=None, eager_end=True)
    await loop.actor.handle_interim(QUESTION, history_seq=None)
    await loop.actor.close()

    assert len(journal.events("eager_end_observed")) == 1
