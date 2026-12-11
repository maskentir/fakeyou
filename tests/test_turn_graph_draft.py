import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any, override

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.meeting_messages import NoHistory
from fakeyou.conversation.participation_graph import JudgeThresholds, TurnJudging
from fakeyou.conversation.reply_draft import HeldEffects, ReplyDrafts
from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.conversation.turn_graph import (
    Responder,
    StateAnswer,
    StateSpeech,
    ToolStartHook,
    TurnInput,
    build_speech_graph,
    build_turn_graph,
)
from fakeyou.conversation.turn_judge import (
    JudgeCache,
    JudgeWindow,
    TurnJudgement,
    WindowSource,
)
from fakeyou.conversation.turn_queue import TurnEvent
from fakeyou.foundation.participation import ParticipationContext
from fakeyou.foundation.speakers import UNIDENTIFIED_PARTICIPANT
from fakeyou.foundation.transcript import TranscriptEvent
from tests._conversation_fakes import judged
from tests._prepared_support import PreparedSpeaker
from tests._turn_context import TurnTestContext

TWIN_REPLY = "Yes, I am here."
QUESTION = "twin, are you there?"
FINAL_JUDGE_SECONDS = 0.05


class Speaker(PreparedSpeaker):
    def __init__(self) -> None:
        self.utterances: list[str] = []
        self.is_speaking = False

    @override
    async def speak(self, utterance: str, **_: Any) -> None:
        self.utterances.append(utterance)

    async def stop_playback(self) -> None:
        return None

    async def stop(self) -> None:
        return None

    def raise_if_failed(self) -> None:
        return None

    async def wait_failed(self) -> None:
        await asyncio.Event().wait()


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def record(self, event: str, *, source: str, **fields: Any) -> None:
        self.rows.append((event, {"source": source, **fields}))

    def reasons(self, event: str) -> list[object]:
        return [fields.get("reason") for name, fields in self.rows if name == event]

    def has(self, event: str) -> bool:
        return any(name == event for name, _ in self.rows)


class Model:
    def __init__(self) -> None:
        self.requests: list[str] = []
        self.held: list[bool] = []
        self.revalidate_ok = True

    def revalidate(self, sentences: tuple[str, ...], events: tuple[TranscriptEvent, ...]) -> bool:
        del sentences, events
        return self.revalidate_ok

    def __call__(
        self,
        batch: tuple[TranscriptEvent, ...],
        hook: ToolStartHook,
        request_id: str,
        /,
        *,
        effects: HeldEffects | None = None,
    ) -> Responder:
        del batch, hook
        if request_id != "revalidate":
            self.requests.append(request_id)
        self.held.append(effects is not None)
        return self

    async def stream_reply(self, transcript: str) -> AsyncIterator[SpokenChunk]:
        del transcript
        yield SpokenChunk(text=TWIN_REPLY, language=DEFAULTS.speech.language)


class History:
    def __init__(self) -> None:
        self.lines: list[Any] = []

    def entries(self) -> list[Any]:
        return self.lines


class SlowFinalJudge:
    def __init__(self, final: TurnJudgement, history: History | None = None) -> None:
        self._final = final
        self._history = history

    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        if window.latest.speaker == UNIDENTIFIED_PARTICIPANT:
            return judged("reply")
        await asyncio.sleep(FINAL_JUDGE_SECONDS)
        if self._history is not None:
            self._history.lines.append(object())
        return self._final


def runtime(
    final: TurnJudgement,
    journal: Journal,
    model: Model,
    history: History | None = None,
    state_speech: StateSpeech | None = None,
) -> TurnTestContext:
    return TurnTestContext(
        speaker=Speaker(),
        journal=journal,
        state_speech=state_speech,
        stream_turn=model,
        judging=TurnJudging(
            cache=JudgeCache(SlowFinalJudge(final, history)),
            windows=WindowSource(history or NoHistory(), window_lines=8, twin_names=("twin",)),
            thresholds=JudgeThresholds(reply=0.6, clarify=0.5),
        ),
        speech=build_speech_graph(),
        drafts=ReplyDrafts(journal),
    )


def final_input(text: str = QUESTION) -> TurnInput:
    return TurnInput(
        event=TurnEvent(kind="final", event_id="e1", at=1.0, payload=text),
        context=ParticipationContext(addressed=False),
        speaking_generation=4,
        transcript_event=TranscriptEvent(
            id="e1",
            timestamp="2026-11-08T10:00:00+00:00",
            source="meeting_audio",
            text=text,
            finalized=True,
            participant_id="Ana",
            speaker_evidence_id=None,
        ),
    )


def interim_input(text: str) -> TurnInput:
    return TurnInput(
        event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=text),
        context=ParticipationContext(addressed=False),
        speaking_generation=4,
    )


async def converse(context: TurnTestContext, interim: str, final: str = QUESTION) -> None:
    graph = build_turn_graph()
    await graph.run(interim_input(interim), context=context)
    await asyncio.sleep(0)
    await graph.run(final_input(final), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()


async def test_an_admitted_turn_speaks_the_draft_started_before_the_judge_finished() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)

    await converse(context, "twin are you")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e1:draft"]
    assert model.held == [True]
    assert journal.has("reply_draft_accepted")


async def test_a_turn_the_judge_silences_never_speaks_its_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("stay_silent"), journal, model)

    await converse(context, "twin are you")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == []
    assert model.requests == ["e1:draft"]
    assert journal.reasons("reply_draft_dropped") == ["not_admitted"]


async def test_a_turn_that_needs_a_look_answers_afresh_and_drops_the_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply", evidence=("screen",)), journal, model)

    await converse(context, "twin are you")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests[0] == "e1:draft"
    assert len(model.requests) == 2
    assert journal.reasons("reply_draft_dropped") == ["key_mismatch"]


async def test_a_line_that_does_not_name_the_twin_starts_no_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)

    await converse(context, "are you", final="are you there?")

    assert not journal.has("reply_draft_started")
    assert "e1:draft" not in model.requests


async def test_a_line_said_while_the_judge_decided_makes_the_turn_answer_afresh() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model, History())

    await converse(context, "twin are you")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.held == [True, False]
    assert journal.reasons("reply_draft_dropped") == ["key_mismatch"]


async def test_a_turn_without_evidence_needs_still_speaks_the_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply", evidence=()), journal, model)

    await converse(context, "twin are you")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e1:draft"]
    assert journal.has("reply_draft_accepted")


async def test_a_draft_starts_on_the_final_without_any_earlier_judgement() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert model.requests == ["e1:draft"]
    assert journal.has("reply_draft_accepted")


async def test_a_state_question_turn_drops_its_draft_and_speaks_the_state_answer() -> None:
    journal, model = Journal(), Model()

    def state_speech(_question: str, _language: str | None) -> StateAnswer:
        return StateAnswer("I can see Ana here.", None)

    context = runtime(
        judged("reply", state_question="attendance"),
        journal,
        model,
        state_speech=state_speech,
    )

    await converse(context, "twin who else is in")

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == ["I can see Ana here."]
    assert journal.reasons("reply_draft_dropped") == ["unused"]
    assert not journal.has("reply_draft_accepted")
    dropped_at = next(
        index for index, (name, _) in enumerate(journal.rows) if name == "reply_draft_dropped"
    )
    selected_at = next(
        index for index, (name, _) in enumerate(journal.rows) if name == "state_answer_selected"
    )
    assert dropped_at < selected_at


async def test_an_interim_prediction_starts_a_draft_the_final_turn_adopts() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    def interim_input(at: float) -> TurnInput:
        return TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=at, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        )

    await graph.run(interim_input(0.5), context=context)
    await asyncio.sleep(0.08)
    await graph.run(interim_input(0.6), context=context)
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft"]
    names = [name for name, _ in journal.rows]
    assert names.index("reply_draft_started") < names.index("reply_draft_accepted")
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted[0].get("interim") is True


async def test_disabled_interim_drafts_never_start_from_a_prediction() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    context.drafts = ReplyDrafts(journal, interim_enabled=False)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    def interim_input(at: float) -> TurnInput:
        return TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=at, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        )

    await graph.run(interim_input(0.5), context=context)
    await asyncio.sleep(0.08)
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e1:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is not True


async def test_a_naming_interim_starts_a_draft_before_any_prediction() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert journal.has("reply_draft_started")

    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is True


async def test_an_interim_start_never_supersedes_a_running_final_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    final_run = asyncio.create_task(graph.run(final_input(), context=context))
    await asyncio.sleep(0.02)
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await final_run
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e1:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("request_id") == "e1:draft"
    assert accepted[0].get("interim") is not True


async def test_a_stale_interim_draft_yields_to_the_next_final_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0.15)
    await graph.run(final_input("twin, who else is here?"), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft", "e1:draft"]
    assert "superseded" in journal.reasons("reply_draft_dropped")


async def test_the_final_noted_in_history_does_not_break_interim_adoption() -> None:
    journal, model = Journal(), Model()
    history = History()
    history.lines.append(SimpleNamespace(id="prev"))
    context = runtime(judged("reply"), journal, model, history=history)
    assert context.judging is not None
    context.judging = TurnJudging(
        cache=JudgeCache(SlowFinalJudge(judged("reply"))),
        windows=context.judging.windows,
        thresholds=context.judging.thresholds,
    )
    graph = build_turn_graph()
    window = context.judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0.15)
    history.lines.append(SimpleNamespace(id="e1"))
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is True


async def test_an_unnaming_interim_starts_no_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        "the weather is nice today",
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    await graph.run(
        TurnInput(
            event=TurnEvent(
                kind="interim", event_id="e0", at=0.5, payload="the weather is nice today"
            ),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )

    assert not journal.has("reply_draft_started")


async def test_an_unattributed_interim_draft_adopts_when_the_final_is_unattributed() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker with unverified identity",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="unknown",
        ),
        context=context,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert journal.has("reply_draft_started")

    await graph.run(
        TurnInput(
            event=TurnEvent(kind="final", event_id="e1", at=1.0, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            transcript_event=TranscriptEvent(
                id="e1",
                timestamp="2026-11-08T10:00:00+00:00",
                source="meeting_audio",
                text=QUESTION,
                finalized=True,
                participant_id="unknown",
                speaker_evidence_id=None,
            ),
        ),
        context=context,
    )
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is True


async def test_a_prefix_interim_draft_adopts_after_revalidation() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        "twin, are you there",
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload="twin, are you there"),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0.15)
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["e0:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is True
    assert accepted[0].get("prefix_revalidated") is True


async def test_a_prefix_interim_draft_falls_back_to_fresh_when_revalidation_fails() -> None:
    journal, model = Journal(), Model()
    model.revalidate_ok = False
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        "twin, are you there",
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload="twin, are you there"),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0.15)
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests[0] == "e0:draft"
    assert len(model.requests) == 2
    assert "revalidation_failed" in journal.reasons("reply_draft_dropped")
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert not accepted


async def test_an_interim_event_aliasing_a_history_entry_still_adopts() -> None:
    journal, model = Journal(), Model()
    history = History()
    history.lines.append(SimpleNamespace(id="prev"))
    context = runtime(judged("reply"), journal, model, history=history)
    assert context.judging is not None
    context.judging = TurnJudging(
        cache=JudgeCache(SlowFinalJudge(judged("reply"))),
        windows=context.judging.windows,
        thresholds=context.judging.thresholds,
    )
    graph = build_turn_graph()
    window = context.judging.windows.for_interim(
        QUESTION,
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )
    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="prev", at=0.5, payload=QUESTION),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0.15)
    history.lines.append(SimpleNamespace(id="e1"))
    await graph.run(final_input(), context=context)
    await context.start_pending()
    assert context.drafts is not None
    await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    assert model.requests == ["prev:draft"]
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted
    assert accepted[0].get("interim") is True


async def test_a_two_word_naming_interim_starts_no_draft() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()
    judging = context.judging
    assert judging is not None
    window = judging.windows.for_interim(
        "Rani Twin",
        twin_speaking=False,
        purpose="interim",
        history_seq=None,
        speaker="Speaker A, shown as Ana, unverified",
    )

    await graph.run(
        TurnInput(
            event=TurnEvent(kind="interim", event_id="e0", at=0.5, payload="Rani Twin"),
            context=ParticipationContext(addressed=False),
            speaking_generation=4,
            judge_window=window,
            participant_id="Ana",
        ),
        context=context,
    )
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    assert not journal.has("reply_draft_started")


async def test_fast_path_decided_agrees_with_a_reply_judgement() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is True
    assert rows[0]["judge_speak"] is True
    assert rows[0]["agree"] is True


async def test_fast_path_decided_disagrees_with_a_silent_judgement() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("stay_silent"), journal, model)
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is True
    assert rows[0]["judge_speak"] is False
    assert rows[0]["agree"] is False


async def test_fast_admission_skips_the_judge_when_enabled() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("stay_silent"), journal, model)
    context.fast_path_admission = True
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is True
    assert rows[0]["judge_speak"] is None


async def test_fast_admission_defers_to_the_judge_on_evidence_markers() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply"), journal, model)
    context.fast_path_admission = True
    graph = build_turn_graph()

    await graph.run(final_input("twin, what color is my shirt?"), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is False
    assert rows[0]["judge_speak"] is True


async def test_fast_admission_defers_to_the_judge_on_state_questions() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply", state_question="attendance"), journal, model)
    context.fast_path_admission = True
    graph = build_turn_graph()

    await graph.run(final_input("twin, who else is here?"), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is False
    assert rows[0]["judge_speak"] is True


async def test_fast_admission_defers_to_the_judge_on_owner_claims() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("reply", owner_claim=True), journal, model)
    context.fast_path_admission = True
    graph = build_turn_graph()

    await graph.run(
        final_input("twin, you already signed off on the release, log that"), context=context
    )
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is False
    assert rows[0]["judge_speak"] is True


async def test_fast_admission_defers_when_the_floor_is_busy() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("stay_silent"), journal, model)
    context.fast_path_admission = True
    context.is_busy = True
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == []
    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows
    assert rows[0]["fast_speak"] is True
    assert rows[0]["judge_speak"] is False
