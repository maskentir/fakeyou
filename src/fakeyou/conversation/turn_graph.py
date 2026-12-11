import asyncio
from collections.abc import (
    Coroutine,
    Mapping,
)
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.delivery import LOOKAHEAD_DEPTH, SentenceSink
from fakeyou.conversation.draft_runtime import (
    _NO_THRESHOLDS,
    INTERIM_DRAFT_MIN_WORDS,
    LANGUAGE_NAMES,
    LOOK_SUBJECTS,
    OWNER_CLAIM_NOTE,
    _drop_draft,
    _start_draft,
    _start_interim_draft,
    _take_draft,
    _turn_responder,
    failed_look_note,
    for_reply,
    language_note,
    plan_for,
    plan_notes,
    reading_of,
)
from fakeyou.conversation.fast_path import fast_path_speak
from fakeyou.conversation.floor import FloorHeld, interrupt_speech
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
    ParticipationRuntime,
    ParticipationState,
    decision_of,
    participate,
)
from fakeyou.conversation.reply_draft import (
    DraftResponder,
)
from fakeyou.conversation.speech_graph import (
    ReplyStreams,
    SpeakUpdate,
    SpeechGraph,
    SpeechInput,
    SpeechRuntime,
    SpeechState,
    TurnDropped,
    _respond_within,
    build_speech_graph,
    respond,
    route_after_respond,
    route_after_speak,
    speak_reply,
    speech_failed,
)
from fakeyou.conversation.thinking_cue import (
    CueSpeaker,
    CueState,
    CueTurn,
    ThinkingCue,
    cue_when_slow,
    speak_opener,
)
from fakeyou.conversation.turn_judge import JudgeWindow
from fakeyou.conversation.turn_queue import (
    DeferredTurn,
    PendingFinals,
)
from fakeyou.conversation.turn_recovery import (
    TurnScope,
    record_agent_failed,
    record_agent_finished,
    record_agent_started,
    record_drop,
    turn_request_id,
)
from fakeyou.conversation.turn_runtime import (
    _ADMITTED,
    CHAT_ALREADY_SENT_LINES,
    Admission,
    BargeTrigger,
    BoundEffects,
    CommandPort,
    ConversationPhase,
    EarlyGate,
    EvidencePort,
    IngestRoute,
    PlannedTurn,
    Responder,
    SentenceLimits,
    Speaker,
    StateAnswer,
    StateSpeech,
    StreamTurnFactory,
    ToolStartHook,
    TurnContext,
    TurnGraphState,
    TurnInput,
    TurnPlanning,
    TurnRoute,
    WholeResponder,
    WholeTurnFactory,
    _admission_current,
    _admitted_count,
    _advance_admitted,
    _bound,
    _busy,
    _chat_current,
    _closed,
    _fail,
    _floor_generation,
    _move_phase,
    _paused,
    _raise_if_failed,
    _turn_current,
    cancel_speech,
    record_barge_in,
    route_after_ingest,
    route_after_participation,
    take_floor_for_final,
    tool_start_hook,
    turn_drop_outcome,
)
from fakeyou.foundation.gathered_evidence import GatheredEvidence
from fakeyou.foundation.publication import SentenceBinding, sentence_digest
from fakeyou.foundation.transcript import TranscriptEvent, with_system_notes
from fakeyou.foundation.triggers import ReplyChannel
from fakeyou.observability.faults import capture_error
from fakeyou.observability.journal import JournalSink
from fakeyou.observability.provider_faults import classify_exception
from fakeyou.perception.scrub import scrub_internal_refs
from fakeyou.session.commands import CommandOutcome, CommandSpec
from fakeyou.session.facts import StateQuestion
from fakeyou.session.intent import EvidenceNeed, Reading
from fakeyou.speech.contract import (
    PreparedSpeech,
    PublicationSpeaker,
    speak_no_visual,
)

__all__ = [
    "BoundEffects",
    "CHAT_ALREADY_SENT_LINES",
    "CommandPort",
    "EarlyGate",
    "PlannedTurn",
    "Responder",
    "SentenceLimits",
    "Speaker",
    "StateAnswer",
    "StreamTurnFactory",
    "TurnContext",
    "TurnGraphState",
    "TurnInput",
    "TurnPlanning",
    "WholeResponder",
    "record_barge_in",
    "route_after_ingest",
    "route_after_participation",
    "take_floor_for_final",
    "tool_start_hook",
    "turn_drop_outcome",
    "cancel_speech",
    "ConversationPhase",
    "EvidencePort",
    "WholeTurnFactory",
    "StateSpeech",
    "ToolStartHook",
    "Admission",
    "BargeTrigger",
    "IngestRoute",
    "TurnRoute",
    "LOOKAHEAD_DEPTH",
    "SentenceSink",
    "OWNER_CLAIM_NOTE",
    "failed_look_note",
    "for_reply",
    "language_note",
    "plan_for",
    "plan_notes",
    "reading_of",
    "LANGUAGE_NAMES",
    "LOOK_SUBJECTS",
    "SpeechInput",
    "SpeechRuntime",
    "TurnDropped",
    "SpeechGraph",
    "build_speech_graph",
    "ReplyStreams",
    "SpeechState",
    "SpeakUpdate",
    "respond",
    "route_after_respond",
    "route_after_speak",
    "speak_reply",
    "speech_failed",
]


_NO_VISUAL_STATE: frozenset[StateQuestion] = frozenset(
    {"attendance", "participant_count", "own_action_status"}
)


def _prefetch_judgement(state: TurnGraphState, runtime: TurnContext) -> JudgeWindow | None:
    judging = runtime.judging
    text = state["transcript_text"]
    if judging is None or state.get("pending", False) or not text.strip():
        return None
    if state.get("voice_active", False) and not runtime.speaker.is_speaking:
        return None
    window = state.get("judge_window")
    if window is None:
        window = judging.windows.for_interim(
            text, twin_speaking=runtime.speaker.is_speaking, purpose="interim", history_seq=None
        )
    judging.cache.prefetch(window)
    return window


async def _participate(
    state: TurnGraphState,
    runtime: TurnContext,
) -> dict[str, ParticipationDecision | DecisionSource | str | None]:
    if state.get("admission") == "admit":
        return {"failure": None}
    event = state.get("transcript_event")
    if event is None:
        raise ValueError("a final turn carries its transcript event")
    judging = runtime.judging
    window = (
        judging.windows.for_final(event, twin_speaking=runtime.speaker.is_speaking, purpose="final")
        if judging is not None
        else None
    )
    if window is not None:
        _start_draft(runtime, event, window)
    admitted = False
    try:
        result = await participate(
            ParticipationState(
                window=window,
                context=state["context"],
                transcript_id=state["event"].event_id,
                last_participation=None,
                decision_source=None,
            ),
            ParticipationRuntime(
                journal=runtime.journal,
                thresholds=judging.thresholds if judging is not None else _NO_THRESHOLDS,
                cache=judging.cache if judging is not None else None,
                twin_busy=_busy(runtime) or (judging is not None and runtime.speaker.is_speaking),
                authority_level=str(getattr(runtime, "participation_level", "addressed")),
            ),
        )
        decision = result["last_participation"]
        if window is not None:
            verdict = fast_path_speak(
                window.latest.text,
                names_twin=window.names_twin,
                twin_speaking=window.twin_speaking,
            )
            judge_speak = (
                isinstance(decision, ParticipationDecision)
                and decision.decision in _ADMITTED
                and decision.addressee == "twin"
            )
            runtime.journal.record(
                "fast_path_decided",
                source="agent",
                fast_speak=verdict,
                judge_speak=judge_speak,
                agree=verdict == judge_speak,
            )
        admitted = isinstance(decision, ParticipationDecision) and decision.decision in _ADMITTED
    finally:
        if not admitted:
            _drop_draft(runtime, (event,), "not_admitted")
    return {
        "participation": result["last_participation"],
        "decision_source": result["decision_source"],
        "failure": None,
    }


class TurnSink:
    def __init__(
        self,
        runtime: TurnContext,
        scope: TurnScope | None,
        transcript_id: str,
        generations: tuple[int, int],
        *,
        streamed: bool,
    ) -> None:
        self._runtime = runtime
        self._scope = scope
        self._transcript_id = transcript_id
        self._generation, self._floor_generation = generations
        self._streamed = streamed
        self._stop_mark = runtime.barge.stream_stops
        self._spoken = 0
        self._offered = 0
        self._started = False
        self._queued = False
        self._indices: dict[PreparedSpeech, int] = {}
        self._publication_evidence: GatheredEvidence | None = None
        self._publication_needs: tuple[str, ...] = ()

    @property
    def started(self) -> bool:
        return self._started

    def bind_reply(self, event: TranscriptEvent) -> None:
        self._publication_evidence = (
            event.evidence if isinstance(event.evidence, GatheredEvidence) else None
        )
        self._publication_needs = tuple(
            need for need in event.evidence_needs if need in {"screen", "participant"}
        )

    async def prepare(self, sentence: str, language: str) -> PreparedSpeech | None:
        sentence_index = self._offered
        self._offered += 1
        scrubbed = scrub_internal_refs(sentence)
        if not scrubbed:
            return None
        prepared = await self._runtime.speaker.prepare(
            scrubbed,
            sentence_index=sentence_index,
            transcript_id=self._transcript_id,
            language=language,
        )
        if prepared is None:
            return None
        self._indices[prepared] = sentence_index
        self._bind_publication(prepared, sentence_index)
        if not self._queued and self._drop_outcome() is None:
            _move_phase(self._runtime, "queued", self._transcript_id)
            self._queued = True
        return prepared

    def _bind_publication(self, prepared: PreparedSpeech, sentence_index: int) -> None:
        speaker = self._runtime.speaker
        if not isinstance(speaker, PublicationSpeaker):
            return
        context = speaker.publication_context
        if context is None or self._scope is None:
            return
        gathered = self._publication_evidence
        if self._publication_needs and gathered is None:
            return
        binding = SentenceBinding(
            publication_id=context.id_factory(),
            meeting_id=context.meeting_id,
            turn_id=self._transcript_id,
            transcript_id=self._transcript_id,
            request_id=self._scope.request_id,
            sentence_index=sentence_index,
            sentence_hash=sentence_digest(prepared.text),
            gather_attempt_id=gathered.gather_attempt_id if gathered is not None else None,
            required_kinds=self._publication_needs,
            evidence=gathered.provenance if gathered is not None else (),
            scope=gathered.scope
            if self._publication_needs and gathered is not None
            else "no_visual",
        )
        speaker.bind_publication(prepared, binding)

    async def say(self, prepared: PreparedSpeech) -> None:
        runtime = self._runtime
        index = self._indices.get(prepared, prepared.sentence_index)
        self._started = True
        if self._streamed and index is not None:
            self._check_live(index)
        _raise_if_failed(runtime)
        runtime.barge.rearm()
        await runtime.speaker.speak_prepared(prepared)
        self._spoken += 1

    def _check_live(self, index: int) -> None:
        outcome = self._drop_outcome()
        if outcome is None:
            return
        detail, reason = outcome
        record_drop(
            self._runtime.journal, self._scope, sentence_index=index, detail=detail, reason=reason
        )
        raise TurnDropped(detail)

    def _drop_outcome(self) -> tuple[str, str] | None:
        runtime = self._runtime
        if _paused(runtime):
            return "paused", "paused"
        stopped = runtime.barge.stream_stops != self._stop_mark
        if stopped or not _turn_current(runtime, self._generation, self._floor_generation):
            return turn_drop_outcome(runtime, self._generation)
        if not _bound(runtime):
            return "closed", "close"
        return None


def _turn_scope(runtime: TurnContext, transcript_id: str, generation: int) -> TurnScope:
    floor = runtime.floor
    return TurnScope(
        request_id=turn_request_id(transcript_id, generation),
        transcript_id=transcript_id,
        generation=generation,
        started=floor.now(),
        clock=floor.now,
        response_timeout_seconds=runtime.response_timeout_seconds,
    )


def _turn_whole(
    runtime: TurnContext, batch: tuple[TranscriptEvent, ...], hook: ToolStartHook
) -> WholeResponder | None:
    factory = runtime.whole_turn
    if factory is None:
        return runtime.whole
    return factory(batch, hook)


def _speech_context(
    runtime: TurnContext,
    sink: SentenceSink,
    scope: TurnScope | None,
    generations: tuple[int, int],
    transcript_id: str,
) -> "SpeechRuntime":
    generation, floor_generation = generations
    return SpeechRuntime(
        responder=runtime.responder,
        sink=sink,
        journal=runtime.journal,
        floor=runtime.floor,
        transcript_id=transcript_id,
        scope=scope,
        response_timeout_seconds=runtime.response_timeout_seconds,
        paused=lambda: runtime.is_paused,
        held=True,
        current=partial(_turn_current, runtime, generation, floor_generation),
        raise_if_failed=runtime.raise_if_failed,
        bound=lambda: runtime.is_bound,
        faults=runtime.faults,
        drop_detail=partial(_drop_detail, runtime, generation),
    )


def _drop_detail(runtime: TurnContext, generation: int) -> str:
    return turn_drop_outcome(runtime, generation)[0]


def _raise_reply_failure(output: Mapping[str, object]) -> None:
    error = output.get("error")
    if output.get("failure") == "reply_failed" and isinstance(error, Exception):
        raise error


def _finish_turn(
    runtime: TurnContext,
    output: Mapping[str, object],
    transcript_id: str,
    generations: tuple[int, int],
    *,
    streamed: bool,
) -> None:
    if streamed:
        _raise_if_failed(runtime)
    generation, _floor_generation = generations
    if _closed(runtime) or runtime.admitted.count != generation:
        return
    if output.get("completed"):
        _move_phase(runtime, "listening" if output.get("delivered") else "waiting", transcript_id)
    elif output.get("silent"):
        _move_phase(runtime, "waiting", transcript_id)


MAX_PENDING_PLANS = 32
UNJUDGED_EVIDENCE: tuple[EvidenceNeed, ...] = ("chat_history",)


async def with_evidence(
    runtime: TurnContext, question: str, event: TranscriptEvent
) -> TranscriptEvent:
    if runtime.evidence is None or not event.evidence_needs:
        return event
    evidence = await runtime.evidence(question, event.evidence_needs, event.id)
    notes = [
        failed_look_note(need, str(result.get("code")))
        for need, result in evidence.items()
        if isinstance(result, Mapping) and result.get("code") != "ok"
    ]
    return replace(event, text=with_system_notes(event.text, notes), evidence=evidence)


async def _run_action(runtime: TurnContext, planned: PlannedTurn) -> CommandOutcome | None:
    action, commands = planned.plan.action, runtime.commands
    if action is None or commands is None:
        return None
    return await commands.run(
        CommandSpec(action.kind, action.emoji or ""),
        plan_id=planned.plan.plan_id,
        ordinal=0,
        actor=planned.actor,
    )


async def _leave(runtime: TurnContext, planned: PlannedTurn) -> CommandOutcome | None:
    if not planned.plan.leave or runtime.commands is None:
        return None
    return await runtime.commands.run(
        CommandSpec("leave"), plan_id=planned.plan.plan_id, ordinal=1, actor=planned.actor
    )


def _record_plan(runtime: TurnContext, event_id: str, planned: PlannedTurn) -> None:
    plan = planned.plan
    runtime.plan_recorded(event_id, plan.plan_id)
    runtime.journal.record(
        "plan_selected",
        source="agent",
        transcript_id=event_id,
        plan_id=plan.plan_id,
        template=plan.template,
        output=plan.output,
        evidence=list(plan.evidence),
        action=plan.action.kind if plan.action is not None else None,
        leave=plan.leave,
        refusals=[f"{refusal.what}:{refusal.reason}" for refusal in plan.refusals],
        actor=planned.actor,
    )


async def act_first(
    runtime: TurnContext, final: TranscriptEvent, planned: PlannedTurn
) -> tuple[bool, CommandOutcome | None]:
    plan = planned.plan
    if plan.action is not None and runtime.commands is not None:
        _move_phase(runtime, "acting", final.id)
    outcome = await _run_action(runtime, planned)
    if plan.template == "leave_only":
        await _leave(runtime, planned)
        return True, outcome
    if plan.action_only and (outcome is None or not outcome.not_done) and not plan.refusals:
        return True, outcome
    return plan.template == "silent", outcome


async def answer_state(
    runtime: TurnContext,
    final: TranscriptEvent,
    planned: PlannedTurn,
    generation: int,
    bound: BoundEffects | None = None,
) -> bool:
    question = planned.plan.state_question
    if question is None or runtime.state_speech is None:
        return False
    if planned.plan.output == "chat" and bound is not None and bound.chat is not None:
        _drop_draft(runtime, (final,), "unused")
        await _withhold_chat(runtime, final, planned, generation, bound)
        return True
    answer = runtime.state_speech(question, planned.plan.language)
    if answer is None:
        return False
    _drop_draft(runtime, (final,), "unused")
    text = answer.text
    runtime.journal.record(
        "state_answer_selected",
        source="agent",
        transcript_id=final.id,
        question=question,
        output=planned.plan.output,
    )
    if planned.plan.output == "chat":
        if runtime.commands is not None:
            _move_phase(runtime, "acting", final.id)
            await runtime.commands.run(
                CommandSpec("send_chat", text),
                plan_id=planned.plan.plan_id,
                ordinal=2,
                actor=planned.actor,
            )
        _move_phase(runtime, "listening", final.id)
        return True
    if not _admission_current(runtime, generation):
        return True
    _move_phase(runtime, "queued", final.id)
    language = runtime.sentences.language if runtime.sentences is not None else None
    if question in _NO_VISUAL_STATE:
        await speak_no_visual(runtime.speaker, text, transcript_id=final.id, language=language)
    elif not await _speak_state_bound(runtime, final.id, generation, answer, language):
        await runtime.speaker.speak(text, transcript_id=final.id, language=language)
    _move_phase(runtime, "listening", final.id)
    return True


async def _run_turn(
    runtime: TurnContext,
    speech: SpeechGraph,
    batch: tuple[TranscriptEvent, ...],
    turn: tuple[TurnScope, int],
    bound: BoundEffects | None = None,
) -> None:
    try:
        await _answer_turn(runtime, speech, batch, turn, bound)
    finally:
        _drop_draft(runtime, batch, "unused")


async def _answer_turn(
    runtime: TurnContext,
    speech: SpeechGraph,
    batch: tuple[TranscriptEvent, ...],
    turn: tuple[TurnScope, int],
    bound: BoundEffects | None,
) -> None:
    scope, generation = turn
    final = batch[-1]
    judged = runtime.plans.pop(final.id, None)
    planned = judged or plan_for(
        runtime, final, Reading("speak", "unjudged"), "speech", owner_claim=False
    )
    done, outcome = await act_first(runtime, final, planned)
    if done:
        if _admission_current(runtime, generation):
            _move_phase(runtime, "waiting", final.id)
        return
    if await answer_state(runtime, final, planned, generation, bound):
        return
    if planned.plan.output == "chat":
        if bound is not None and bound.chat is not None:
            await _withhold_chat(runtime, final, planned, generation, bound)
            return
        await _deliver_chat(runtime, final, planned, generation, outcome)
        return
    reply_event = for_reply(final, planned, outcome or (bound.chat if bound else None))
    if judged is None:
        reply_event = replace(reply_event, evidence_needs=UNJUDGED_EVIDENCE)
    farewell = Farewell()
    try:
        await _speak_reply(runtime, speech, batch, reply_event, (scope, generation, farewell))
    finally:
        if farewell.started:
            await _leave(runtime, planned)


@dataclass(slots=True)
class Farewell:
    started: bool = False


async def _speak_reply(
    runtime: TurnContext,
    speech: SpeechGraph,
    batch: tuple[TranscriptEvent, ...],
    reply_event: TranscriptEvent,
    turn: tuple[TurnScope, int, Farewell],
) -> None:
    final = batch[-1]
    scope, generation, farewell = turn
    floor_generation = _floor_generation(runtime)
    generations = (generation, floor_generation)
    hook = tool_start_hook(runtime, generation, floor_generation, final.id)
    request_id = turn_request_id(final.id, generation)
    streamed = runtime.whole_turn is None and runtime.whole is None
    sink = TurnSink(runtime, scope, final.id, generations, streamed=streamed)
    cue_state = CueState()
    gate = runtime.early_gate(final.id)
    cue_turn = CueTurn(
        final.id,
        partial(_cue_blocker, runtime, sink, generations, cue_state, gate),
        state=cue_state,
        source=final.source,
    )
    draft = await _take_draft(runtime, batch, reply_event, hook) if streamed else None
    opener = (
        _start_opener(runtime, cue_turn, gate)
        if reply_event.evidence_needs and draft is None
        else None
    )
    cue = _start_cue(runtime, cue_turn)
    try:
        if draft is not None:
            reply_batch = batch
            responder: Responder | None = DraftResponder(draft)
        else:
            reply_batch = (*batch[:-1], await with_evidence(runtime, final.text, reply_event))
            responder = (
                _turn_responder(runtime, reply_batch, hook, request_id) if streamed else None
            )
        sink.bind_reply(reply_batch[-1] if draft is None else reply_event)
        context = replace(
            _speech_context(runtime, sink, scope, generations, final.id),
            responder=responder,
            whole=_turn_whole(runtime, reply_batch, hook),
            sentences=runtime.sentences,
            cue_state=cue_state,
        )
        output = await speech.ainvoke(
            SpeechInput(
                transcript=final.text,
                speaking_generation=floor_generation,
                transcript_event=final,
            ),
            context=context,
        )
    finally:
        farewell.started = sink.started
        if draft is not None:
            await draft.cancel()
        await _settle_cue(opener)
        await _settle_cue(cue)
        if cue_state.played and not sink.started:
            runtime.journal.record(
                "thinking_cue_orphaned",
                source="agent",
                transcript_id=final.id,
                detail="no_answer",
            )
    _raise_reply_failure(output)
    _finish_turn(runtime, output, final.id, generations, streamed=streamed)


def _start_cue(runtime: TurnContext, turn: CueTurn) -> asyncio.Task[None] | None:
    cue, speaker = runtime.cue, runtime.speaker
    if cue is None or runtime.shadow or not isinstance(speaker, CueSpeaker):
        return None
    return asyncio.create_task(cue_when_slow(cue, speaker, runtime.journal, turn))


def _start_opener(
    runtime: TurnContext, turn: CueTurn, gate: EarlyGate | None
) -> asyncio.Task[None] | None:
    cue, speaker = runtime.cue, runtime.speaker
    if cue is None or runtime.shadow or not isinstance(speaker, CueSpeaker):
        return None
    return asyncio.create_task(_speak_gated_opener(cue, speaker, runtime.journal, turn, gate))


async def _speak_gated_opener(
    cue: ThinkingCue,
    speaker: CueSpeaker,
    journal: JournalSink,
    turn: CueTurn,
    gate: EarlyGate | None,
) -> None:
    if gate is not None:
        await gate.settled.wait()
    await speak_opener(cue, speaker, journal, turn)


async def _settle_cue(task: asyncio.Task[None] | None) -> None:
    if task is None:
        return
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)


def _cue_blocker(
    runtime: TurnContext,
    sink: TurnSink,
    generations: tuple[int, int],
    state: CueState,
    gate: EarlyGate | None,
) -> str | None:
    generation, floor_generation = generations
    if sink.started:
        return "answered"
    if state.played:
        return "opener_played"
    if gate is not None and gate.resumed:
        return "early_withdrawn"
    if _paused(runtime) or not _bound(runtime):
        return "paused"
    if not _turn_current(runtime, generation, floor_generation):
        return "stale"
    others = runtime.others_speaking
    if others is not None and others():
        return "floor_busy"
    return None


async def _held(
    runtime: TurnContext,
    work: Coroutine[Any, Any, None],
    scope: TurnScope,
    channel: ReplyChannel = "voice",
) -> bool:
    if channel == "chat":
        await work
        return True
    floor = runtime.floor
    return await floor.hold(
        work,
        transcript_id=scope.transcript_id,
        request_id=scope.request_id,
        generation=scope.generation,
    )


def _turn_dropped(runtime: TurnContext) -> None:
    if _closed(runtime):
        raise asyncio.CancelledError
    _raise_if_failed(runtime)


async def _speak_state_bound(
    runtime: TurnContext,
    transcript_id: str,
    generation: int,
    answer: StateAnswer,
    language: str | None,
) -> bool:
    speaker = runtime.speaker
    provenance = answer.provenance
    if provenance is None or not isinstance(speaker, PublicationSpeaker):
        return False
    context = speaker.publication_context
    if context is None:
        return False
    prepared = await speaker.prepare(
        answer.text, sentence_index=0, transcript_id=transcript_id, language=language
    )
    if prepared is None:
        return True
    speaker.bind_publication(
        prepared,
        SentenceBinding(
            publication_id=context.id_factory(),
            meeting_id=context.meeting_id,
            turn_id=transcript_id,
            transcript_id=transcript_id,
            request_id=turn_request_id(transcript_id, generation),
            sentence_index=0,
            sentence_hash=sentence_digest(prepared.text),
            gather_attempt_id=None,
            required_kinds=(),
            evidence=(),
            scope="state" if provenance.known else "no_visual",
            state=provenance,
        ),
    )
    await speaker.speak_prepared(prepared)
    return True


async def recover_turn(
    runtime: TurnContext, error: Exception, generation: int, transcript_id: str
) -> None:
    recovery = runtime.recovery
    if recovery.record_failure(error, transcript_id):
        _fail(runtime, error)
        return
    _move_phase(runtime, "waiting", transcript_id)
    if not _bound(runtime) or _admitted_count(runtime) != generation:
        return
    if not recovery.should_apologize:
        return
    speaker = runtime.speaker
    _, speech_error = await capture_error(
        lambda: speak_no_visual(speaker, recovery.failed_line, transcript_id=transcript_id)
    )
    if speech_error is not None:
        _fail(runtime, speech_error)


async def _settle_outcome(
    runtime: TurnContext,
    outcome: tuple[bool | None, Exception | None],
    generation: int,
    transcript_id: str,
) -> None:
    completed, error = outcome
    if isinstance(error, FloorHeld):
        raise error
    if error is not None:
        await recover_turn(runtime, error, generation, transcript_id)
    elif completed:
        runtime.recovery.record_success()
    else:
        _turn_dropped(runtime)


async def _drain_pending(runtime: TurnContext, speech: SpeechGraph, queue: PendingFinals) -> None:
    while queue.pending and not _closed(runtime):
        batch = queue.take()
        bound = runtime.take_bound_effects([event.id for event in batch]).get(batch[-1].id)
        generation = _admitted_count(runtime)
        transcript_id = batch[-1].id
        _move_phase(runtime, "weighing", transcript_id)
        _raise_if_failed(runtime)
        scope = _turn_scope(runtime, transcript_id, generation)
        record_agent_started(runtime.journal, scope)
        runtime.barge.interrupted = False
        work = _run_turn(runtime, speech, batch, (scope, generation), bound)
        outcome = await capture_error(partial(_held, runtime, work, scope, "voice"))
        await _settle_outcome(runtime, outcome, generation, transcript_id)


async def drain_turns(runtime: TurnContext, speech: SpeechGraph, queue: PendingFinals) -> None:
    _, error = await capture_error(partial(_drain_pending, runtime, speech, queue))
    if error is not None:
        _fail(runtime, error)


async def _chat_reading(runtime: TurnContext, event: TranscriptEvent) -> tuple[Reading, bool]:
    judging = runtime.judging
    if judging is None:
        return Reading("speak", "chat_named"), False
    window = judging.windows.for_final(
        event, twin_speaking=runtime.speaker.is_speaking, purpose="chat"
    )
    judgement, _error = await capture_error(partial(judging.cache.judgement, window))
    if judgement is None:
        if window.names_twin:
            return Reading("speak", "chat_named"), False
        return Reading("silent", "chat_unjudged"), False
    verdict = decision_of(
        judgement,
        judging.thresholds,
        named=window.names_twin,
        sole_human_responder=window.sole_human_responder,
        twin_busy=window.twin_speaking,
    )
    return reading_of(verdict), verdict.owner_claim


async def _deliver_chat(
    runtime: TurnContext,
    event: TranscriptEvent,
    planned: PlannedTurn,
    generation: int,
    outcome: CommandOutcome | None,
) -> None:
    factory, commands = runtime.chat_turn, runtime.commands
    if factory is None or commands is None:
        runtime.journal.record(
            "chat_reply_dropped", source="agent", transcript_id=event.id, reason="no_chat_channel"
        )
        return
    hook = tool_start_hook(runtime, generation, None, event.id)
    reply_event = await with_evidence(runtime, event.text, for_reply(event, planned, outcome))
    reply = await _respond_within(
        factory((reply_event,), hook), event.text, runtime.response_timeout_seconds
    )
    if not _chat_current(runtime):
        raise TurnDropped("closed" if _closed(runtime) else "paused")
    text = scrub_internal_refs(reply.text)
    sent: CommandOutcome | None = None
    if text:
        _move_phase(runtime, "acting", event.id)
        sent = await commands.run(
            CommandSpec("send_chat", text),
            plan_id=planned.plan.plan_id,
            ordinal=2,
            actor=planned.actor,
        )
        runtime.journal.record(
            "chat_reply_finished",
            source="agent",
            transcript_id=event.id,
            state=sent.state,
            chars=len(text),
            authority_level=str(getattr(runtime, "participation_level", "addressed")),
        )
    if sent is not None and not sent.not_done:
        await _leave(runtime, planned)
    _move_phase(runtime, "listening" if text else "waiting", event.id)


async def _withhold_chat(
    runtime: TurnContext,
    event: TranscriptEvent,
    planned: PlannedTurn,
    generation: int,
    bound: BoundEffects,
) -> None:
    sent = bound.chat
    assert sent is not None
    runtime.journal.record(
        "chat_reply_dropped",
        source="agent",
        transcript_id=event.id,
        reason="already_dispatched",
        action_id=sent.command_id,
        state=sent.state,
        revised=bound.revised,
        early_transcript_id=bound.early_transcript_id,
    )
    if not bound.revised or not _admission_current(runtime, generation):
        _move_phase(runtime, "waiting", event.id)
        return
    language = planned.plan.language or DEFAULTS.speech.language
    line = CHAT_ALREADY_SENT_LINES.get(language, CHAT_ALREADY_SENT_LINES[DEFAULTS.speech.language])
    _move_phase(runtime, "queued", event.id)
    await runtime.speaker.speak(line, transcript_id=event.id, language=language)
    _move_phase(runtime, "listening", event.id)


async def _run_chat_turn(runtime: TurnContext, event: TranscriptEvent, generation: int) -> None:
    reading, owner_claim = await _chat_reading(runtime, event)
    planned = plan_for(runtime, event, reading, "chat", owner_claim=owner_claim)
    _record_plan(runtime, event.id, planned)
    if planned.plan.template == "silent":
        _move_phase(runtime, "waiting", event.id)
        return
    done, outcome = await act_first(runtime, event, planned)
    if done:
        _move_phase(runtime, "waiting", event.id)
        return
    if await answer_state(runtime, event, planned, generation):
        return
    await _deliver_chat(runtime, event, planned, generation, outcome)


async def run_deferred_turn(runtime: TurnContext, speech: SpeechGraph, turn: DeferredTurn) -> bool:
    event = turn.event
    generation = _admitted_count(runtime)
    _move_phase(runtime, "weighing", event.id)
    scope = _turn_scope(runtime, event.id, generation)
    record_agent_started(runtime.journal, scope)
    if turn.channel == "chat":
        work = _run_chat_turn(runtime, event, generation)
    else:
        work = _run_turn(runtime, speech, (event,), (scope, generation))
    completed, error = await capture_error(partial(_held, runtime, work, scope, turn.channel))
    if isinstance(error, FloorHeld):
        raise error
    if turn.channel == "chat":
        _journal_chat_turn_end(runtime, scope, error)
    if isinstance(error, TurnDropped) or (error is None and not completed):
        return False
    if error is not None:
        if runtime.faults is not None:
            runtime.faults.record(classify_exception("agent", error, operation="deferred_turn"))
        runtime.journal.record(
            "deferred_turn_failed",
            source="agent",
            transcript_id=event.id,
            channel=turn.channel,
            error_type=type(error).__name__,
        )
        _move_phase(runtime, "waiting", event.id)
    return True


def _journal_chat_turn_end(runtime: TurnContext, scope: TurnScope, error: Exception | None) -> None:
    if isinstance(error, TurnDropped):
        runtime.journal.record(
            "agent_cancelled",
            source="agent",
            request_id=scope.request_id,
            transcript_id=scope.transcript_id,
            generation=scope.generation,
            reason=str(error),
            duration_ms=scope.duration_ms(),
        )
        return
    if error is not None:
        record_agent_failed(runtime.journal, scope)
        return
    record_agent_finished(runtime.journal, scope)


def _final_of(state: TurnGraphState) -> TranscriptEvent:
    event = state.get("transcript_event")
    if event is not None:
        return event
    turn = state["event"]
    return TranscriptEvent(
        id=turn.event_id,
        timestamp=datetime.fromtimestamp(turn.at, UTC).isoformat(),
        source="meeting_audio",
        text=turn.payload,
        finalized=True,
        participant_id="unknown",
        speaker_evidence_id=None,
    )


async def _admit_final(
    state: TurnGraphState, runtime: TurnContext
) -> dict[str, int | str | None | tuple[str, ...]]:
    final = _final_of(state)
    if runtime.shadow:
        _drop_draft(runtime, (final,), "not_admitted")
        runtime.journal.record(
            "transcript_suppressed", source="agent", transcript_id=final.id, reason="shadow"
        )
        return {"speaking_generation": state["speaking_generation"]}
    verdict = state.get("participation")
    if verdict is not None:
        planned = plan_for(
            runtime, final, reading_of(verdict), "speech", owner_claim=verdict.owner_claim
        )
        _record_plan(runtime, final.id, planned)
        if planned.plan.template == "silent":
            _drop_draft(runtime, (final,), "not_admitted")
            return {"speaking_generation": state["speaking_generation"]}
        runtime.plans[final.id] = planned
        for stale in list(runtime.plans)[:-MAX_PENDING_PLANS]:
            del runtime.plans[stale]
    runtime.queue.admit(final)
    _advance_admitted(runtime)
    if _busy(runtime):
        _move_phase(runtime, "interrupted", final.id)
    await take_floor_for_final(runtime, final.text)
    runtime.request_pending()
    return {"speaking_generation": runtime.floor.generation}


async def ingest_turn(state: TurnGraphState) -> dict[str, str | ParticipationDecision]:
    event = state["event"]
    if event.kind not in ("final", "stop", "interim"):
        raise ValueError(f"turn graph takes final, interim or stop events, got {event.kind}")
    update: dict[str, str | ParticipationDecision] = {"transcript_text": event.payload}
    if event.kind == "final" and state.get("admission") == "admit":
        update["participation"] = ParticipationDecision(
            decision="speak", confidence=1.0, reason_code="unaddressed_admitted"
        )
    return update


async def record_turn_failure(state: TurnGraphState, context: TurnContext) -> None:
    context.journal.record("turn_failed", source="agent", code=state["failure"])


@dataclass(frozen=True, slots=True)
class _TurnNodes:
    async def refresh(self, state: TurnGraphState, context: TurnContext) -> None:
        window = _prefetch_judgement(state, context) or state.get("judge_window")
        if window is None or context.judging is None:
            return
        if (
            not window.names_twin
            or window.twin_speaking
            or len(window.latest.text.split()) < INTERIM_DRAFT_MIN_WORDS
        ):
            return
        _start_interim_draft(context, state, window)

    async def decide(
        self, state: TurnGraphState, context: TurnContext
    ) -> dict[str, ParticipationDecision | DecisionSource | str | None]:
        return await _participate(state, context)

    async def speak(
        self, state: TurnGraphState, context: TurnContext
    ) -> dict[str, int | str | None | tuple[str, ...]]:
        if state["event"].kind == "stop":
            return {
                "speaking_generation": await interrupt_speech(
                    context.floor, state["speaking_generation"]
                )
            }
        return await _admit_final(state, context)


class TurnRunner:
    def __init__(self, nodes: _TurnNodes) -> None:
        self._nodes = nodes

    async def run(self, model_input: TurnInput, context: TurnContext) -> TurnGraphState:
        optional: dict[str, object] = {
            key: value for key, value in model_input.items() if key in TurnInput.__optional_keys__
        }
        state = cast(
            TurnGraphState,
            {
                **optional,
                "event": model_input["event"],
                "context": model_input["context"],
                "speaking_generation": model_input["speaking_generation"],
                "transcript_text": "",
                "participation": None,
                "failure": None,
            },
        )
        state = cast(TurnGraphState, {**state, **await ingest_turn(state)})
        ingested = route_after_ingest(state)
        if ingested == "refresh":
            await self._nodes.refresh(state, context)
            return state
        if ingested == "participation":
            state = cast(TurnGraphState, {**state, **await self._nodes.decide(state, context)})
            decided = route_after_participation(state)
            if decided == "failed":
                await record_turn_failure(state, context)
                return state
            if decided == "end":
                return state
        state = cast(TurnGraphState, {**state, **await self._nodes.speak(state, context)})
        return state


def build_turn_graph() -> TurnRunner:
    return TurnRunner(_TurnNodes())
