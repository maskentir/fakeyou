import asyncio
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast, override

import pytest

from fakeyou.audio.voice_activity import SlotBinder
from fakeyou.config.identifiers import SessionId
from fakeyou.conversation.meeting_messages import NoHistory
from fakeyou.conversation.meeting_turns import TurnInteraction, build_meeting_turns
from fakeyou.conversation.turn_judge import JudgeWindow, TurnJudgement
from fakeyou.foundation.speakers import UNIDENTIFIED_PARTICIPANT
from fakeyou.foundation.transcript import TranscriptEvent, TranscriptUpdate
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.orchestration import kernel_port
from fakeyou.orchestration.kernel_port import KernelPort, TurnSignal
from fakeyou.orchestration.transcript import (
    DrainOptions,
    TranscriptDrain,
    TranscriptSinks,
    build_transcript_callback,
)
from fakeyou.orchestration.turn_feed import EarlyCommit, TurnFeed
from fakeyou.persistence.record import MeetingRecord, TranscriptEntry, meeting_record_path
from fakeyou.session.contracts import ChatObserved
from fakeyou.session.kernel import SessionKernel
from tests._audio_fakes import FakeReplyAudio
from tests._conversation_fakes import FakeResponder, ScriptedJudge, judged
from tests._conversation_support import event
from tests._persistence_fakes import RecordingJournal

QUESTION = "Rani, when is the beta?"


class Conversation:
    def __init__(self) -> None:
        self.order: list[str] = []
        self.started: list[str] = []
        self.voice_edges: list[bool] = []
        self.turn_ends: list[float] = []
        self.finals: list[TranscriptEvent] = []
        self.interims: list[str] = []
        self.speakers: list[str] = []
        self.chats: list[TranscriptEvent] = []
        self.release = asyncio.Event()
        self.release.set()
        self.judging = asyncio.Event()
        self.interim_heard = asyncio.Event()

    def note_speech(self, *, active: bool) -> None:
        self.voice_edges.append(active)

    def note_turn_end(self, *, probability: float) -> None:
        self.turn_ends.append(probability)

    async def handle_interim(
        self,
        text: str,
        *,
        history_seq: int,
        speaker: str = UNIDENTIFIED_PARTICIPANT,
        participant_id: str = "",
        eager_end: bool = False,
    ) -> None:
        del history_seq, participant_id, eager_end
        self.interims.append(text)
        self.speakers.append(speaker)
        self.interim_heard.set()

    async def receive_final(self, event: TranscriptEvent) -> None:
        self.started.append(event.text)
        self.judging.set()
        await self.release.wait()
        self.finals.append(event)
        self.order.append(f"final:{event.text}")

    def receive_chat(self, event: TranscriptEvent) -> bool:
        self.chats.append(event)
        self.order.append(f"chat:{event.text}")
        return True


class Setup:
    def __init__(
        self,
        tmp_path: Path,
        conversation: Conversation,
        *,
        hold: float | None = None,
        per_stream: bool = False,
    ) -> None:
        del hold
        self.conversation = conversation
        self.journal = RecordingJournal("meeting-9")
        self.record = MeetingRecord(meeting_record_path(tmp_path, SessionId("meeting-9")))
        self.kernel = KernelPort.for_meeting("meeting-9")
        self.kernel.call_state("in_call")
        self.moments: list[str] = []
        self.drain: TranscriptDrain = build_transcript_callback(
            sinks=TranscriptSinks(self.journal, self.record, kernel=self.kernel),
            binder=SlotBinder(),
            voice_activity=None,
            options=DrainOptions(per_stream_enabled=per_stream),
        )
        self.feed = TurnFeed(
            cast(Any, conversation),
            journal=self.journal,
            on_final=self.observe_moment,
        )
        self.feed.attach(self.kernel)

    async def observe_moment(self, event: TranscriptEvent) -> None:
        self.moments.append(event.text)

    async def speak_then_pause(self, text: str) -> None:
        await self.drain.on_interim(TranscriptUpdate(text=text, final=False))
        await self.drain.on_vad(active=False)
        await self.kernel.settled()
        for _ in range(5):
            await asyncio.sleep(0)

    async def final(self, text: str, *, stream_id: str = "") -> None:
        await self.drain(
            TranscriptUpdate(
                text=text,
                final=True,
                timestamp="2026-10-25T01:00:00+00:00",
                stream_id=stream_id,
            )
        )

    async def close(self) -> None:
        await self.feed.close()
        self.record.close()


class RealSetup:
    def __init__(
        self,
        tmp_path: Path,
        *,
        responder: FakeResponder | None = None,
        verdict: Callable[[JudgeWindow], TurnJudgement] | None = None,
        record_history: bool = False,
    ) -> None:
        self.journal = RecordingJournal("meeting-9")
        self.record = MeetingRecord(meeting_record_path(tmp_path, SessionId("meeting-9")))
        self.kernel = KernelPort.for_meeting("meeting-9")
        self.kernel.call_state("in_call")
        self.moments: list[str] = []
        self.audio = FakeReplyAudio()
        self.turns = build_meeting_turns(
            responder or FakeResponder(),
            interaction=TurnInteraction(
                twin_names=["Rani"],
                judge=ScriptedJudge(verdict or (lambda _window: judged("reply"))),
                history=self.record if record_history else NoHistory(),
            ),
            diagnostics=Diagnostics(journal=self.journal),
        )
        self.turns.actor.configure_barge_in(enabled=False)
        self.turns.actor.bind(self.audio)
        self.drain: TranscriptDrain = build_transcript_callback(
            sinks=TranscriptSinks(self.journal, self.record, kernel=self.kernel),
            binder=SlotBinder(),
            voice_activity=None,
            options=DrainOptions(),
        )
        self.feed = TurnFeed(
            self.turns.actor,
            journal=self.journal,
            early=EarlyCommit(0.0, self.drain.early_event),
            on_final=self.observe_moment,
        )
        self.feed.attach(self.kernel)

    async def observe_moment(self, event: TranscriptEvent) -> None:
        self.moments.append(event.text)

    async def settle_all(self) -> None:
        await self.kernel.settled()
        await asyncio.wait_for(self.turns.actor.wait_idle(), 5)
        await self.kernel.settled()

    async def speak_then_pause(self, text: str) -> None:
        await self.drain.on_interim(TranscriptUpdate(text=text, final=False))
        await self.drain.on_vad(active=False)
        await self.settle_all()

    async def final(self, text: str) -> None:
        await self.drain(
            TranscriptUpdate(
                text=text,
                final=True,
                timestamp="2026-10-25T01:00:00+00:00",
            )
        )

    async def close(self) -> None:
        await self.feed.close()
        await self.turns.actor.close()
        self.record.close()


def recorded(record: MeetingRecord) -> list[str]:
    return [entry.text for entry in record.entries() if isinstance(entry, TranscriptEntry)]


async def test_a_finished_question_is_answered_before_the_final(tmp_path: Path) -> None:
    setup = RealSetup(tmp_path)

    await setup.speak_then_pause(QUESTION)
    await setup.final(QUESTION)
    await setup.settle_all()

    assert setup.audio.spoken == [QUESTION]
    assert recorded(setup.record) == [QUESTION]
    assert [row["event"] for row in setup.journal.events("early_turn_verified")] == [
        "early_turn_verified"
    ]
    await setup.close()


async def test_an_early_turn_reaches_the_kernel_dialogue_before_the_final(
    tmp_path: Path,
) -> None:
    setup = RealSetup(tmp_path)

    await setup.speak_then_pause(QUESTION)

    assert [line.text for line in setup.kernel.state.dialogue.lines] == [QUESTION]
    await setup.final(QUESTION)
    await setup.settle_all()
    assert setup.audio.spoken == [QUESTION]
    await setup.close()


async def test_a_final_swallowed_by_an_early_turn_still_reaches_the_moments(
    tmp_path: Path,
) -> None:
    setup = RealSetup(tmp_path)

    await setup.speak_then_pause(QUESTION)
    await setup.final(QUESTION)
    await setup.settle_all()

    assert setup.moments == [QUESTION]
    await setup.close()


async def test_without_a_ready_judgement_the_final_starts_the_turn(tmp_path: Path) -> None:
    setup = RealSetup(
        tmp_path,
        verdict=lambda window: judged("reply", finished=window.latest.text.endswith("beta?")),
    )

    await setup.speak_then_pause("Rani, so about the")
    await setup.final("Rani, so about the beta?")
    await setup.settle_all()

    assert setup.audio.spoken == ["Rani, so about the beta?"]
    await setup.close()


async def test_a_turn_end_score_reaches_the_conversation(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation())

    setup.kernel.turn_end(0.9)
    setup.kernel.drain()
    await setup.feed.idle()

    assert setup.conversation.turn_ends == [0.9]
    await setup.close()


async def test_early_commit_stays_off_without_a_hold(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None)

    await setup.speak_then_pause(QUESTION)

    assert setup.conversation.finals == []
    assert setup.conversation.interims == [QUESTION]
    assert setup.conversation.voice_edges == [False]
    await setup.close()


async def test_interims_keep_flowing_while_a_final_is_being_judged(tmp_path: Path) -> None:
    conversation = Conversation()
    conversation.release.clear()
    setup = Setup(tmp_path, conversation, hold=None)

    await setup.final(QUESTION)
    setup.kernel.drain()
    await asyncio.wait_for(conversation.judging.wait(), timeout=2)
    await setup.drain.on_interim(TranscriptUpdate(text="Wait, stop", final=False))
    setup.kernel.drain()
    await asyncio.wait_for(conversation.interim_heard.wait(), timeout=2)

    assert (conversation.interims, conversation.finals) == (["Wait, stop"], [])
    assert conversation.speakers == [UNIDENTIFIED_PARTICIPANT]
    conversation.release.set()
    await setup.kernel.settled()
    assert [event.text for event in conversation.finals] == [QUESTION]
    await setup.close()


async def test_every_final_of_one_stream_window_is_judged(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None, per_stream=True)

    await setup.final("Rani, first?", stream_id="slot-0")
    await setup.final("Rani, second?", stream_id="slot-1")
    await setup.kernel.settled()

    assert [event.text for event in setup.conversation.finals] == ["Rani, first?", "Rani, second?"]
    await setup.close()


async def test_a_chat_line_reaches_the_conversation_through_the_kernel(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None)
    heard = TranscriptEvent(
        id="chat#1",
        timestamp="2026-10-25T01:00:00+00:00",
        source="meeting_chat",
        text="Rani, the link?",
        finalized=True,
        participant_id="dev-ayu",
        speaker_evidence_id=None,
    )

    setup.kernel.chat(
        ChatObserved(
            message_id="chat#1", device_id="dev-ayu", text=heard.text, own=False, backlog=False
        ),
        heard=heard,
    )
    await setup.kernel.settled()

    assert setup.conversation.chats == [heard]
    assert [line.text for line in setup.kernel.state.dialogue.lines] == ["Rani, the link?"]
    await setup.close()


async def test_a_failing_consumer_is_recorded_and_the_lane_keeps_going(tmp_path: Path) -> None:
    class Broken(Conversation):
        @override
        async def handle_interim(
            self,
            text: str,
            *,
            history_seq: int,
            speaker: str = UNIDENTIFIED_PARTICIPANT,
            participant_id: str = "",
            eager_end: bool = False,
        ) -> None:
            if text == "boom":
                raise RuntimeError("broken")
            await super().handle_interim(
                text,
                history_seq=history_seq,
                speaker=speaker,
                participant_id=participant_id,
                eager_end=eager_end,
            )

    setup = Setup(tmp_path, Broken(), hold=None)

    await setup.drain.on_interim(TranscriptUpdate(text="boom", final=False))
    await setup.drain.on_interim(TranscriptUpdate(text="after", final=False))
    await setup.kernel.settled()

    assert setup.conversation.interims == ["after"]
    [fault] = setup.journal.events("fault_recorded")
    assert fault["detail"] == "turn_feed_voice: RuntimeError"
    await setup.close()


async def test_the_kernel_has_reduced_a_final_before_the_conversation_sees_it(
    tmp_path: Path,
) -> None:
    seen: list[int] = []
    setup = Setup(tmp_path, Conversation(), hold=None)
    kernel = setup.kernel

    class Watching(Conversation):
        @override
        async def receive_final(self, event: TranscriptEvent) -> None:
            seen.append(len(kernel.state.dialogue.lines))
            await super().receive_final(event)

    watching = TurnFeed(cast(Any, Watching()), journal=setup.journal)
    watching.attach(kernel)
    await setup.final(QUESTION)
    await kernel.settled()

    assert seen == [1]
    await watching.close()
    await setup.close()


def chat_event(text: str) -> TranscriptEvent:
    return TranscriptEvent(
        id=f"chat-{text}",
        timestamp="2026-10-25T01:00:00+00:00",
        source="meeting_chat",
        text=text,
        finalized=True,
        participant_id="dev-ayu",
        speaker_evidence_id=None,
    )


def offer_chat(kernel: KernelPort, text: str) -> None:
    kernel.chat(
        ChatObserved(
            message_id=f"chat-{text}", device_id="dev-ayu", text=text, own=False, backlog=False
        ),
        heard=chat_event(text),
    )


async def test_an_early_turn_is_admitted_after_the_final_being_prepared(
    tmp_path: Path,
) -> None:
    gate = asyncio.Event()
    responder = FakeResponder(gate)
    setup = RealSetup(tmp_path, responder=responder)

    await setup.final("Rani, first?")
    setup.kernel.drain()
    await asyncio.wait_for(responder.started.wait(), timeout=2)
    await setup.drain.on_interim(TranscriptUpdate(text="Rani, second?", final=False))
    await setup.drain.on_vad(active=False)
    setup.kernel.drain()
    for _ in range(20):
        await asyncio.sleep(0)

    assert setup.journal.events("early_turn_started")
    assert setup.audio.spoken == []
    gate.set()
    await asyncio.wait_for(setup.settle_all(), timeout=5)
    started = [row["request_id"] for row in setup.journal.events("agent_started")]
    assert [request.rsplit(":", 1)[1] for request in started] == ["1", "2"]
    assert [row["reason"] for row in setup.journal.events("agent_cancelled")] == ["new_final"]
    assert setup.audio.spoken == ["Rani, second?"]
    await setup.close()


async def test_a_chat_after_a_final_reaches_the_turns_after_it(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None)

    await setup.final(QUESTION)
    offer_chat(setup.kernel, "Rani, the link?")
    await setup.kernel.settled()

    assert setup.conversation.order == [f"final:{QUESTION}", "chat:Rani, the link?"]
    await setup.close()


async def test_a_lane_survives_work_that_was_cancelled_under_it(tmp_path: Path) -> None:
    class Cancelling(Conversation):
        @override
        async def handle_interim(
            self,
            text: str,
            *,
            history_seq: int,
            speaker: str = UNIDENTIFIED_PARTICIPANT,
            participant_id: str = "",
            eager_end: bool = False,
        ) -> None:
            if text == "cancelled":
                raise asyncio.CancelledError
            await super().handle_interim(
                text,
                history_seq=history_seq,
                speaker=speaker,
                participant_id=participant_id,
                eager_end=eager_end,
            )

    setup = Setup(tmp_path, Cancelling(), hold=None)

    await setup.drain.on_interim(TranscriptUpdate(text="cancelled", final=False))
    await setup.drain.on_interim(TranscriptUpdate(text="after", final=False))
    await asyncio.wait_for(setup.kernel.settled(), timeout=2)

    assert setup.conversation.interims == ["after"]
    [fault] = setup.journal.events("fault_recorded")
    assert fault["detail"] == "turn_feed_voice: CancelledError"
    await setup.close()


async def test_a_closed_feed_takes_no_more_work(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None)
    await setup.feed.close()

    await setup.drain.on_interim(TranscriptUpdate(text="late", final=False))
    await asyncio.wait_for(setup.kernel.settled(), timeout=2)

    assert setup.conversation.interims == []
    setup.record.close()


async def test_a_failing_turn_consumer_does_not_stop_the_kernel(tmp_path: Path) -> None:
    class Exploding:
        def accept(self, signal: TurnSignal) -> None:
            raise RuntimeError(f"cannot take {type(signal).__name__}")

        async def idle(self) -> None:
            return None

    setup = Setup(tmp_path, Conversation(), hold=None)
    setup.kernel.on_turn(Exploding())

    await setup.final(QUESTION)
    await setup.kernel.settled()

    assert [event.text for event in setup.conversation.finals] == [QUESTION]
    await setup.close()


async def test_the_turns_hear_nothing_once_the_call_has_ended(tmp_path: Path) -> None:
    setup = Setup(tmp_path, Conversation(), hold=None)
    setup.kernel.call_state("left")

    await setup.final(QUESTION)
    await setup.kernel.settled()

    assert setup.conversation.finals == []
    await setup.close()


async def test_payloads_the_kernel_never_reached_are_journaled_when_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(kernel_port, "TURN_PAYLOAD_LIMIT", 2)
    journal = RecordingJournal("meeting-9")
    kernel = KernelPort.for_meeting("meeting-9", journal=journal)
    kernel.on_turn(cast(Any, SimpleNamespace(accept=lambda _signal: None)))

    for text in ("one", "two", "three"):
        kernel.interim(event("i", text, finalized=False), history_seq=0)

    [evicted] = journal.events("turn_payload_dropped")
    assert evicted["kind"] == "HeardInterim"


async def test_a_dead_kernel_is_recorded_as_a_fault() -> None:
    journal = RecordingJournal("meeting-9")
    session = SessionKernel(session_id="meeting-9", attempt_id="attempt-1")
    kernel = KernelPort(session, journal=journal)

    def explode(_state: object, _event: object) -> None:
        raise RuntimeError("reducer bug")

    async def run() -> None:
        async with kernel.running():
            kernel.interim(event("i", "anything", finalized=False), history_seq=0)
            await asyncio.sleep(0.01)

    session.subscribe(explode)
    with pytest.raises(RuntimeError, match="reducer bug"):
        await run()
    await asyncio.sleep(0)

    [fault] = journal.events("fault_recorded")
    assert fault["detail"] == "session_kernel: RuntimeError"


async def test_an_interim_is_judged_against_the_meeting_as_it_was_when_heard(
    tmp_path: Path,
) -> None:
    windows: list[JudgeWindow] = []

    def verdict(window: JudgeWindow) -> TurnJudgement:
        windows.append(window)
        return judged("reply")

    setup = RealSetup(tmp_path, verdict=verdict, record_history=True)

    await setup.drain.on_interim(TranscriptUpdate(text=QUESTION, final=False))
    await setup.final(QUESTION)
    await setup.settle_all()

    assert [(window.purpose, window.latest.text, window.earlier) for window in windows] == [
        ("interim", QUESTION, ())
    ]
    await setup.close()


async def test_an_interim_heard_after_a_final_is_still_judged(tmp_path: Path) -> None:
    windows: list[JudgeWindow] = []

    def verdict(window: JudgeWindow) -> TurnJudgement:
        windows.append(window)
        return judged("stay_silent")

    setup = RealSetup(tmp_path, verdict=verdict, record_history=True)

    await setup.final("Budi, the export flow is fixed.")
    await setup.settle_all()
    await setup.drain.on_interim(TranscriptUpdate(text=QUESTION, final=False))
    await setup.settle_all()

    [interim] = [window for window in windows if window.purpose == "interim"]
    assert [line.text for line in interim.earlier] == ["Budi, the export flow is fixed."]
    await setup.close()


async def test_a_drop_oldest_lane_discards_only_on_overflow() -> None:
    from functools import partial

    from fakeyou.observability.faults import ConsumerSink
    from fakeyou.orchestration.turn_feed import _Lane

    lane = _Lane("voice", ConsumerSink(), maxsize=2, drop_oldest=True)
    calls: list[int] = []

    async def work(n: int) -> None:
        calls.append(n)

    lane.put(partial(work, 1))
    lane.put(partial(work, 2))
    lane.put(partial(work, 3))
    await lane.idle()
    await lane.close()

    assert calls == [2, 3]


async def test_a_bounded_lane_raises_instead_of_dropping_finals() -> None:
    from functools import partial

    import pytest

    from fakeyou.observability.faults import ConsumerSink
    from fakeyou.orchestration.turn_feed import _Lane

    journal = RecordingJournal()
    lane = _Lane("finals", ConsumerSink(journal=journal), maxsize=2)

    async def work() -> None:
        return None

    lane.put(partial(work))
    lane.put(partial(work))
    with pytest.raises(asyncio.QueueFull):
        lane.put(partial(work))
    await lane.close()

    faults = journal.events("fault_recorded")
    assert any(row.get("detail") == "turn_feed_finals: QueueFull" for row in faults)
