import asyncio
import json
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, Literal, NotRequired, Protocol, TypedDict, cast

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.conversation import cap_spoken_reply
from fakeyou.conversation.fast_path import fast_path_speak
from fakeyou.conversation.floor import ActiveSpeech, FloorHeld, SpeechFloor, interrupt_speech
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
    JudgeThresholds,
    ParticipationRuntime,
    ParticipationState,
    TurnJudging,
    decision_of,
    participate,
)
from fakeyou.conversation.reply_draft import (
    DRAFT_REQUEST,
    DraftKey,
    DraftRequest,
    DraftResponder,
    DropReason,
    HeldEffects,
    ReplyDraft,
    ReplyDrafts,
    ToolUse,
)
from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.conversation.sentence_stream import shape_sentences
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
    AdmittedFinals,
    BargeLatch,
    DeferredTurn,
    PendingFinals,
    TurnEvent,
)
from fakeyou.conversation.turn_recovery import (
    TurnRecovery,
    TurnScope,
    record_agent_failed,
    record_agent_finished,
    record_agent_started,
    record_drop,
    record_sentence_dropped,
    turn_request_id,
    within_sentence_budget,
)
from fakeyou.foundation.gathered_evidence import GatheredEvidence
from fakeyou.foundation.language import spoken_language
from fakeyou.foundation.participation import ParticipationContext
from fakeyou.foundation.protocols import SupportsAclose
from fakeyou.foundation.publication import SentenceBinding, StateProvenance, sentence_digest
from fakeyou.foundation.resources import read_package_text
from fakeyou.foundation.speakers import UNIDENTIFIED_PARTICIPANT
from fakeyou.foundation.transcript import TranscriptEvent, spoken_part, with_system_notes
from fakeyou.foundation.triggers import ReplyChannel
from fakeyou.observability.cleanup import close_safely
from fakeyou.observability.faults import FaultReporter, capture_error
from fakeyou.observability.journal import JournalSink
from fakeyou.observability.provider_faults import classify_exception
from fakeyou.perception.scrub import scrub_internal_refs
from fakeyou.session.commands import CommandOutcome, CommandSpec
from fakeyou.session.facts import StateQuestion
from fakeyou.session.intent import EvidenceNeed, Reading, intent_of
from fakeyou.session.planner import TurnPlan, plan_turn, with_language
from fakeyou.session.policy import UNATTRIBUTED, Channel, Grant, authorize
from fakeyou.speech.contract import (
    PreparedSpeech,
    PublicationSpeaker,
    speak_no_visual,
)

_NO_VISUAL_STATE: frozenset[StateQuestion] = frozenset(
    {"attendance", "participant_count", "own_action_status"}
)


class Speaker(Protocol):
    @property
    def is_speaking(self) -> bool: ...

    async def speak(
        self,
        utterance: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> None: ...

    async def prepare(
        self,
        utterance: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> PreparedSpeech | None: ...

    async def speak_prepared(self, prepared: PreparedSpeech) -> None: ...

    async def stop_playback(self) -> None: ...


BargeTrigger = Literal["final", "interim"]
ConversationPhase = Literal[
    "listening", "weighing", "queued", "interrupted", "waiting", "acting", "failed", "closed"
]


def record_barge_in(
    journal: JournalSink,
    trigger: BargeTrigger,
    words: int,
    *,
    decided_by: str | None = None,
    interrupted: ActiveSpeech | None = None,
) -> None:
    fields: dict[str, Any] = {"trigger": trigger, "words": words}
    if decided_by is not None:
        fields["decided_by"] = decided_by
    if interrupted is not None and interrupted.transcript_id is not None:
        fields["interrupted_transcript_id"] = interrupted.transcript_id
    journal.record("barge_in_detected", source="agent", **fields)


def _cancel_request_id(active: ActiveSpeech) -> str | None:
    if active.request_id is not None:
        return active.request_id
    if active.transcript_id is None:
        return None
    return turn_request_id(active.transcript_id, active.generation)


def _cancel_fields(floor: SpeechFloor, active: ActiveSpeech, reason: str) -> dict[str, Any]:
    transcript_id = active.transcript_id
    return {
        "request_id": _cancel_request_id(active),
        "transcript_id": transcript_id,
        "generation": active.generation,
        "reason": reason,
        "duration_ms": (floor.now() - active.started) * 1000,
    }


async def cancel_speech(floor: SpeechFloor, journal: JournalSink, *, reason: str) -> None:
    active = floor.active
    if active is None or active.task.done():
        return
    journal.record(
        "agent_cancel_requested", source="agent", **_cancel_fields(floor, active, reason)
    )
    await floor.interrupt(reason)
    journal.record("agent_cancelled", source="agent", **_cancel_fields(floor, active, reason))


class Responder(Protocol):
    def stream_reply(self, transcript: str) -> AsyncIterator[SpokenChunk]: ...


class WholeResponder(Protocol):
    async def respond(self, transcript: str) -> SpokenChunk: ...


ToolStartHook = Callable[[], None]


WholeTurnFactory = Callable[[tuple[TranscriptEvent, ...], ToolStartHook], WholeResponder]


class StreamTurnFactory(Protocol):
    def __call__(
        self,
        batch: tuple[TranscriptEvent, ...],
        hook: ToolStartHook,
        request_id: str,
        /,
        *,
        effects: HeldEffects | None = None,
    ) -> Responder: ...


@dataclass(frozen=True, slots=True)
class PlannedTurn:
    plan: TurnPlan
    actor: str = "unattributed"
    owner_claim: bool = False


class TurnPlanning(Protocol):
    def __call__(
        self, event: TranscriptEvent, reading: Reading, channel: Channel
    ) -> PlannedTurn: ...


@dataclass(frozen=True, slots=True)
class StateAnswer:
    text: str
    provenance: StateProvenance | None = None


StateSpeech = Callable[[StateQuestion, str | None], StateAnswer | None]
EvidencePort = Callable[[str, tuple[str, ...], str | None], Awaitable[Mapping[str, object]]]


@dataclass(frozen=True, slots=True)
class BoundEffects:
    dispatched: tuple[CommandOutcome, ...]
    revised: bool
    early_transcript_id: str

    @property
    def chat(self) -> CommandOutcome | None:
        return next((sent for sent in self.dispatched if sent.kind == "send_chat"), None)


CHAT_ALREADY_SENT_LINES: dict[str, str] = json.loads(read_package_text("spoken_lines.json"))[
    "chat_already_sent"
]


class CommandPort(Protocol):
    async def run(
        self, spec: CommandSpec, *, plan_id: str, ordinal: int, actor: str
    ) -> CommandOutcome: ...

    def withdraw(self, plan_id: str) -> tuple[CommandOutcome, ...]: ...


@dataclass(frozen=True, slots=True)
class SentenceLimits:
    max_sentences: int
    language: str


class EarlyGate(Protocol):
    @property
    def settled(self) -> asyncio.Event: ...

    @property
    def resumed(self) -> bool: ...


class TurnContext(Protocol):
    @property
    def journal(self) -> JournalSink: ...

    @property
    def plans(self) -> dict[str, PlannedTurn]: ...

    @property
    def speaker(self) -> Speaker: ...

    @property
    def floor(self) -> SpeechFloor: ...

    @property
    def queue(self) -> PendingFinals: ...

    @property
    def admitted(self) -> AdmittedFinals: ...

    @property
    def barge(self) -> BargeLatch: ...

    @property
    def recovery(self) -> TurnRecovery: ...

    @property
    def judging(self) -> TurnJudging | None: ...

    @property
    def responder(self) -> Responder | None: ...

    @property
    def sentences(self) -> SentenceLimits | None: ...

    @property
    def whole(self) -> WholeResponder | None: ...

    @property
    def whole_turn(self) -> WholeTurnFactory | None: ...

    @property
    def stream_turn(self) -> StreamTurnFactory | None: ...

    @property
    def chat_turn(self) -> WholeTurnFactory | None: ...

    @property
    def planning(self) -> TurnPlanning | None: ...

    @property
    def commands(self) -> CommandPort | None: ...

    @property
    def state_speech(self) -> StateSpeech | None: ...

    @property
    def evidence(self) -> EvidencePort | None: ...

    @property
    def cue(self) -> ThinkingCue | None: ...

    @property
    def drafts(self) -> ReplyDrafts | None: ...

    def early_gate(self, transcript_id: str) -> EarlyGate | None: ...

    def plan_recorded(self, transcript_id: str, plan_id: str) -> None: ...

    def take_bound_effects(self, transcript_ids: Sequence[str]) -> dict[str, BoundEffects]: ...

    @property
    def faults(self) -> FaultReporter | None: ...

    @property
    def others_speaking(self) -> Callable[[], bool] | None: ...

    @property
    def barge_in(self) -> bool: ...

    @property
    def shadow(self) -> bool: ...

    @property
    def response_timeout_seconds(self) -> float: ...

    @property
    def is_closed(self) -> bool: ...

    @property
    def is_paused(self) -> bool: ...

    @property
    def is_bound(self) -> bool: ...

    @property
    def is_busy(self) -> bool: ...

    def move(self, phase: ConversationPhase, detail: str) -> None: ...

    def fail(self, cause: Exception) -> None: ...

    def raise_if_failed(self) -> None: ...

    def request_pending(self) -> None: ...


def _closed(runtime: TurnContext) -> bool:
    return runtime.is_closed


def _paused(runtime: TurnContext) -> bool:
    return runtime.is_paused


def _bound(runtime: TurnContext) -> bool:
    return runtime.is_bound


def _raise_if_failed(runtime: TurnContext) -> None:
    runtime.raise_if_failed()


def _busy(runtime: TurnContext) -> bool:
    return runtime.is_busy


def _admitted_count(runtime: TurnContext) -> int:
    return runtime.admitted.count


def _advance_admitted(runtime: TurnContext) -> int:
    return runtime.admitted.advance()


def _floor_generation(runtime: TurnContext) -> int:
    return runtime.floor.generation


def _fail(runtime: TurnContext, cause: Exception) -> None:
    runtime.fail(cause)


def _move_phase(runtime: TurnContext, phase: ConversationPhase, detail: str) -> None:
    runtime.move(phase, detail)


def _turn_current(runtime: TurnContext, generation: int, floor_generation: int) -> bool:
    if _closed(runtime):
        return False
    return runtime.admitted.count == generation and runtime.floor.admits(floor_generation)


def _chat_current(runtime: TurnContext) -> bool:
    if _closed(runtime):
        return False
    return not _paused(runtime)


def _admission_current(runtime: TurnContext, generation: int) -> bool:
    if _closed(runtime):
        return False
    return runtime.admitted.count == generation


def _drop_outcome(floor: SpeechFloor) -> tuple[str, str]:
    if floor.last_reason == "close":
        return "closed", "close"
    if floor.last_reason == "interim":
        return "stopped", "interim"
    return "stale_generation", "new_final"


def turn_drop_outcome(runtime: TurnContext, generation: int) -> tuple[str, str]:
    if _closed(runtime):
        return "closed", "close"
    if runtime.admitted.count != generation:
        return "stale_generation", "new_final"
    return "stopped", "interim"


def tool_start_hook(
    runtime: TurnContext, generation: int, floor_generation: int | None, detail: str
) -> ToolStartHook:
    def on_tool_start() -> None:
        if floor_generation is None:
            if _chat_current(runtime):
                _move_phase(runtime, "acting", detail)
                _raise_if_failed(runtime)
        elif _turn_current(runtime, generation, floor_generation):
            _move_phase(runtime, "acting", detail)
            _raise_if_failed(runtime)

    return on_tool_start


async def take_floor_for_final(runtime: TurnContext, transcript_text: str) -> None:
    floor = runtime.floor
    interrupted = floor.active
    await cancel_speech(floor, runtime.journal, reason="new_final")
    if not _bound(runtime):
        return
    speaker = runtime.speaker
    if runtime.barge_in and speaker.is_speaking:
        record_barge_in(
            runtime.journal, "final", len(transcript_text.split()), interrupted=interrupted
        )
    if (runtime.barge_in and speaker.is_speaking) or (_busy(runtime) and not speaker.is_speaking):
        await speaker.stop_playback()


Admission = Literal["rules", "admit"]


class TurnInput(TypedDict):
    event: TurnEvent
    context: ParticipationContext
    speaking_generation: int
    transcript_event: NotRequired[TranscriptEvent | None]
    history: NotRequired[list[TranscriptEvent]]
    addressing_names: NotRequired[tuple[str, ...]]
    pending: NotRequired[bool]
    admission: NotRequired[Admission]
    judge_window: NotRequired[JudgeWindow | None]
    eager_end: NotRequired[bool]
    voice_active: NotRequired[bool]
    participant_id: NotRequired[str]


class TurnGraphState(TypedDict):
    event: TurnEvent
    context: ParticipationContext
    speaking_generation: int
    transcript_text: str
    participation: ParticipationDecision | None
    failure: str | None
    transcript_event: NotRequired[TranscriptEvent | None]
    history: NotRequired[list[TranscriptEvent]]
    addressing_names: NotRequired[tuple[str, ...]]
    pending: NotRequired[bool]
    decision_source: NotRequired[DecisionSource | None]
    admission: NotRequired[Admission]
    delivered: NotRequired[tuple[str, ...]]
    judge_window: NotRequired[JudgeWindow | None]
    eager_end: NotRequired[bool]
    voice_active: NotRequired[bool]
    participant_id: NotRequired[str]


TurnRoute = Literal["speak", "end", "failed"]
IngestRoute = Literal["speak", "participation", "refresh"]
_ADMITTED: frozenset[str] = frozenset({"speak", "clarify"})


def route_after_ingest(state: TurnGraphState) -> IngestRoute:
    kind = state["event"].kind
    if kind == "stop":
        return "speak"
    if kind == "interim":
        return "refresh"
    if state.get("admission") == "admit":
        return "speak"
    return "participation"


def route_after_participation(state: TurnGraphState) -> TurnRoute:
    if state["failure"] is not None:
        return "failed"
    decision = state["participation"]
    if decision is not None and decision.decision in _ADMITTED:
        return "speak"
    return "end"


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


def _interim_event(state: TurnGraphState, window: JudgeWindow) -> TranscriptEvent:
    event = state.get("transcript_event")
    if event is not None:
        return event
    turn = state["event"]
    return TranscriptEvent(
        id=turn.event_id,
        timestamp=datetime.fromtimestamp(turn.at, UTC).isoformat(),
        source="meeting_audio",
        text=turn.payload,
        finalized=False,
        participant_id=state.get("participant_id") or window.latest.speaker,
        speaker_evidence_id=None,
    )


_NO_THRESHOLDS = JudgeThresholds(reply=1.0, clarify=1.0)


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


LOOKAHEAD_DEPTH = 2


class SentenceSink(Protocol):
    async def prepare(self, sentence: str, language: str) -> PreparedSpeech | None: ...

    async def say(self, prepared: PreparedSpeech) -> None: ...


@dataclass(slots=True)
class ReplyStreams:
    reply: AsyncIterator[SpokenChunk] | None = None
    source: AsyncIterator[SpokenChunk] | None = None


@dataclass(frozen=True, slots=True)
class SpeechRuntime:
    responder: Responder | None
    sink: SentenceSink
    journal: JournalSink
    floor: SpeechFloor | None = None
    sentences: SentenceLimits | None = None
    transcript_id: str | None = None
    scope: TurnScope | None = None
    response_timeout_seconds: float = DEFAULTS.conversation.response_timeout_seconds
    whole: WholeResponder | None = None
    paused: Callable[[], bool] | None = None
    held: bool = False
    current: Callable[[], bool] | None = None
    raise_if_failed: Callable[[], None] | None = None
    bound: Callable[[], bool] | None = None
    faults: FaultReporter | None = None
    drop_detail: Callable[[], str] | None = None
    streams: ReplyStreams = field(default_factory=ReplyStreams)
    cue_state: CueState | None = None


class SpeechInput(TypedDict):
    transcript: str
    speaking_generation: int
    transcript_event: NotRequired[TranscriptEvent | None]


class SpeechState(TypedDict):
    transcript: str
    speaking_generation: int
    reply: bool
    failure: str | None
    transcript_event: NotRequired[TranscriptEvent | None]
    delivered: NotRequired[tuple[str, ...]]
    completed: NotRequired[bool]
    error: NotRequired[Exception | None]
    settled: NotRequired[bool]
    silent: NotRequired[bool]
    agent_journaled: NotRequired[bool]


type SpeechGraph = CompiledStateGraph[SpeechState, SpeechRuntime, SpeechInput, SpeechState]


class TurnDropped(Exception):
    pass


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


def _turn_responder(
    runtime: TurnContext,
    batch: tuple[TranscriptEvent, ...],
    hook: ToolStartHook,
    request_id: str,
    effects: HeldEffects | None = None,
) -> Responder | None:
    factory = runtime.stream_turn
    if factory is None:
        return runtime.responder
    return factory(batch, hook, request_id, effects=effects)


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


_NO_GRANT = Grant(frozenset())
MAX_PENDING_PLANS = 32
UNJUDGED_EVIDENCE: tuple[EvidenceNeed, ...] = ("chat_history",)


def reading_of(verdict: ParticipationDecision) -> Reading:
    return Reading(
        decision=verdict.decision,
        reason=verdict.reason_code,
        meet_action=verdict.meet_action,
        reaction_emoji=verdict.reaction_emoji,
        action_only=verdict.action_only,
        requests_chat=verdict.requests_chat,
        evidence=verdict.evidence_needs,
        state_question=verdict.state_question,
        language=verdict.language,
    )


def plan_for(
    runtime: TurnContext,
    event: TranscriptEvent,
    reading: Reading,
    channel: Channel,
    *,
    owner_claim: bool,
) -> PlannedTurn:
    language = spoken_language(spoken_part(event.text)) or reading.language
    if runtime.planning is not None:
        planned = runtime.planning(event, reading, channel)
        return replace(planned, plan=with_language(planned.plan, language), owner_claim=owner_claim)
    authorization = authorize(
        intent_of(reading), actor=UNATTRIBUTED, channel=channel, grant=_NO_GRANT
    )
    plan = plan_turn(authorization, channel=channel, plan_id=f"plan-{event.id}")
    return PlannedTurn(with_language(plan, language), owner_claim=owner_claim)


_OUTCOME_NOTES: dict[str, str] = {
    "effect_observed": "{kind} is done; say so plainly, the way a participant would.",
    "effect_unobserved": (
        "{kind} was done but you could not see it take effect; do not say anyone saw it."
    ),
    "unknown": "It is not known whether {kind} happened; say you are not sure it went through.",
    "dispatching": "It is not known whether {kind} happened; say you are not sure it went through.",
}
_REFUSAL_NOTES: dict[str, str] = {
    "unattributed_actor": (
        "You did not {what} because the request could not be tied to a participant in this "
        "call; say so briefly."
    ),
    "not_permitted": "You are not permitted to {what} in this meeting; decline briefly.",
    "chat_not_permitted": "You may not write in the meeting chat; answer by voice instead.",
    "browser_unavailable": "You cannot {what} right now because the meeting controls are "
    "unavailable; say so briefly.",
}


LANGUAGE_NAMES: Mapping[str, str] = {"en": "English", "id": "Indonesian"}
LOOK_SUBJECTS: Mapping[str, str] = {
    "screen": "the shared screen",
    "participant": "the participant's camera",
    "chat_history": "the meeting chat",
}


def language_note(language: str | None) -> str | None:
    name = LANGUAGE_NAMES.get(language or "")
    return f"The participant spoke {name}; answer in {name}." if name else None


def failed_look_note(need: str, code: str) -> str:
    subject = LOOK_SUBJECTS.get(need, need)
    return (
        f"Your look at {subject} did not work ({code}): say you could not see it, and do not "
        "claim to see or describe anything there."
    )


OWNER_CLAIM_NOTE = (
    "The speaker says the owner already approved, decided or committed to something. Do not "
    "accept, confirm or record that as a fact: say it is not in your records and that the "
    "owner has to confirm it."
)


def plan_notes(
    plan: TurnPlan, outcome: CommandOutcome | None, *, owner_claim: bool = False
) -> tuple[str, ...]:
    notes = [
        _REFUSAL_NOTES[refusal.reason].format(what=refusal.what.replace("_", " "))
        for refusal in plan.refusals
    ]
    if owner_claim:
        notes.append(OWNER_CLAIM_NOTE)
    language = language_note(plan.language)
    if language is not None:
        notes.append(language)
    if outcome is not None:
        kind = outcome.kind.replace("_", " ")
        template = _OUTCOME_NOTES.get(outcome.state, "{kind} did not happen.")
        notes.append(template.format(kind=kind[0].upper() + kind[1:]))
    if plan.output == "chat":
        notes.append(
            "Your reply is posted in the meeting chat exactly as you write it: write only the "
            "message, and if the participant dictated the words, write exactly those words."
        )
    if plan.leave:
        notes.append("You will leave the call right after this reply.")
    if plan.clarify and not plan.refusals:
        notes.append("Ask one short question about which of the requests to do first.")
    return tuple(notes)


def for_reply(
    event: TranscriptEvent, planned: PlannedTurn, outcome: CommandOutcome | None
) -> TranscriptEvent:
    plan = planned.plan
    notes = plan_notes(plan, outcome, owner_claim=planned.owner_claim)
    return replace(
        event,
        text=with_system_notes(event.text, notes),
        evidence_needs=plan.evidence,
        owner_claim=planned.owner_claim,
    )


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


DRAFTED_TEMPLATES = frozenset({"speech_only", "evidence_then_speech"})


def _streams_replies(runtime: TurnContext) -> bool:
    return runtime.stream_turn is not None and runtime.whole_turn is None and runtime.whole is None


def _history_size(runtime: TurnContext, exclude: Collection[str] = ()) -> int:
    judging = runtime.judging
    if judging is None:
        return 0
    excluded = set(exclude)
    return sum(
        1
        for entry in judging.windows.history.entries()
        if getattr(entry, "id", None) not in excluded
    )


SPECULATIVE_READING = Reading("speak", "speculative")
INTERIM_DRAFT_MIN_WORDS = 4


def _start_draft(
    runtime: TurnContext, event: TranscriptEvent, window: JudgeWindow, *, interim: bool = False
) -> None:
    drafts = runtime.drafts
    if (
        drafts is None
        or window.twin_speaking
        or runtime.shadow
        or not _streams_replies(runtime)
        or not (window.names_twin or interim)
        or (interim and drafts.has_interim(event.participant_id))
        or (interim and drafts.has_final_draft())
        or (interim and not drafts.interim_enabled)
        or (not interim and _interim_slot_blocks(runtime, event))
    ):
        return
    drafts.start(
        event.id,
        partial(_open_draft, runtime, event),
        interim=interim,
        participant_id=event.participant_id,
    )


def _start_interim_draft(runtime: TurnContext, state: TurnGraphState, window: JudgeWindow) -> None:
    event = _interim_event(state, window)
    if event.participant_id == UNIDENTIFIED_PARTICIPANT:
        return
    _start_draft(runtime, event, window, interim=True)


def _interim_slot_blocks(runtime: TurnContext, event: TranscriptEvent) -> bool:
    drafts = runtime.drafts
    if drafts is None or not drafts.has_interim_slot():
        return False
    if drafts.interim_pending():
        return True
    spec = _speculative_draft(runtime, event)
    return drafts.adoptable_interim(spec[0] if spec is not None else None)


def _speculative_draft(
    runtime: TurnContext, event: TranscriptEvent
) -> tuple[DraftKey, TranscriptEvent] | None:
    planned = plan_for(runtime, event, SPECULATIVE_READING, "speech", owner_claim=False)
    if planned.plan.template not in DRAFTED_TEMPLATES or planned.plan.action is not None:
        return None
    reply_event = for_reply(event, planned, None)
    excluded = {event.id} if event.finalized else set()
    key = DraftKey.of((event,), reply_event, history=_history_size(runtime, excluded))
    return key, reply_event


async def _open_draft(runtime: TurnContext, event: TranscriptEvent) -> DraftRequest | None:
    spec = _speculative_draft(runtime, event)
    if spec is None:
        return None
    key, reply_event = spec
    request_id = f"{event.id}:{DRAFT_REQUEST}"
    effects, tool = HeldEffects(), ToolUse()

    async def chunks() -> AsyncIterator[SpokenChunk]:
        responder = _turn_responder(runtime, (reply_event,), tool.start, request_id, effects)
        if responder is None:
            return
        async for chunk in responder.stream_reply(event.text):
            yield chunk

    return DraftRequest(key, request_id, chunks(), effects, tool)


async def _take_draft(
    runtime: TurnContext,
    batch: tuple[TranscriptEvent, ...],
    reply_event: TranscriptEvent,
    on_tool_start: ToolStartHook,
) -> ReplyDraft | None:
    drafts = runtime.drafts
    if drafts is None:
        return None
    await drafts.await_opening()

    def revalidate(draft: ReplyDraft) -> bool:
        responder = _turn_responder(runtime, batch, on_tool_start, "revalidate")
        method = getattr(responder, "revalidate", None) if responder is not None else None
        if method is None:
            return False
        texts = draft.texts()
        return bool(texts) and bool(method(texts, batch))

    draft = drafts.take(
        DraftKey.of(
            batch,
            reply_event,
            history=_history_size(runtime, {event.id for event in batch}),
        ),
        revalidate,
    )
    if draft is not None:
        draft.accept(on_tool_start)
    return draft


def _drop_draft(
    runtime: TurnContext, events: tuple[TranscriptEvent, ...], reason: DropReason
) -> None:
    drafts = runtime.drafts
    if drafts is not None:
        drafts.drop(
            [event.id for event in events],
            reason,
            participant_ids=[event.participant_id for event in events],
        )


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


class _RecordingSink:
    def __init__(self, inner: SentenceSink, delivered: list[str]) -> None:
        self._inner = inner
        self._delivered = delivered

    async def prepare(self, sentence: str, language: str) -> PreparedSpeech | None:
        return await self._inner.prepare(sentence, language)

    async def say(self, prepared: PreparedSpeech) -> None:
        await self._inner.say(prepared)
        self._delivered.append(prepared.text)


class _SupersedableSink:
    def __init__(
        self,
        inner: SentenceSink,
        floor: SpeechFloor,
        generation: int,
        context: "SpeechRuntime",
        delivered: list[str],
    ) -> None:
        self._inner = inner
        self._floor = floor
        self._generation = generation
        self._context = context
        self._delivered = delivered

    async def prepare(self, sentence: str, language: str) -> PreparedSpeech | None:
        return await self._inner.prepare(sentence, language)

    async def say(self, prepared: PreparedSpeech) -> None:
        if self._floor.admits(self._generation):
            await self._inner.say(prepared)
            return
        detail, reason = _drop_outcome(self._floor)
        record_drop(
            self._context.journal,
            self._context.scope,
            sentence_index=len(self._delivered),
            detail=detail,
            reason=reason,
        )
        await prepared.aclose()


async def _close_stream(stream: object, faults: FaultReporter | None) -> None:
    if isinstance(stream, SupportsAclose):
        await close_safely(stream.aclose, source="agent", operation="close_stream", faults=faults)


async def _replay(sentences: tuple[SpokenChunk, ...]) -> AsyncIterator[SpokenChunk]:
    for sentence in sentences:
        yield sentence


async def _deliver(replies: AsyncIterator[SpokenChunk], sink: SentenceSink) -> None:
    queue: asyncio.Queue[PreparedSpeech | None] = asyncio.Queue(maxsize=LOOKAHEAD_DEPTH + 1)
    slots = asyncio.Semaphore(LOOKAHEAD_DEPTH)
    producer = asyncio.create_task(_produce(replies, sink, queue, slots))
    taken: list[PreparedSpeech] = []
    try:
        while True:
            sentence = await queue.get()
            if sentence is None:
                break
            slots.release()
            taken.append(sentence)
            await sink.say(sentence)
        await producer
    finally:
        await _close_producer(producer)
        for sentence in taken:
            await sentence.aclose()
        await _close_queued(queue)


async def _produce(
    replies: AsyncIterator[SpokenChunk],
    sink: SentenceSink,
    queue: asyncio.Queue[PreparedSpeech | None],
    slots: asyncio.Semaphore,
) -> None:
    held: PreparedSpeech | None = None
    try:
        async for chunk in replies:
            await slots.acquire()
            sentence = await sink.prepare(chunk.text, chunk.language)
            if sentence is None:
                slots.release()
                continue
            held = sentence
            queue.put_nowait(sentence)
            held = None
    finally:
        if held is not None:
            await held.aclose()
        queue.put_nowait(None)


async def _close_producer(producer: asyncio.Task[None]) -> None:
    producer.cancel()
    await asyncio.gather(producer, return_exceptions=True)


async def _close_queued(queue: asyncio.Queue[PreparedSpeech | None]) -> None:
    while not queue.empty():
        sentence = queue.get_nowait()
        if sentence is not None:
            await sentence.aclose()


def _reply_stream(runtime: SpeechRuntime, transcript: str) -> AsyncIterator[SpokenChunk]:
    responder = runtime.responder
    if responder is None:
        raise RuntimeError("a streamed reply needs a responder")
    replies = responder.stream_reply(transcript)
    limits = runtime.sentences
    if limits is None:
        return replies
    return shape_sentences(replies, max_sentences=limits.max_sentences, language=limits.language)


def _whole_update(
    *,
    reply: bool = False,
    failure: str | None = None,
    error: Exception | None = None,
    settled: bool = False,
    silent: bool = False,
) -> dict[str, Any]:
    return {
        "reply": reply,
        "failure": failure,
        "error": error,
        "completed": False,
        "delivered": (),
        "settled": settled,
        "silent": silent,
        "agent_journaled": reply,
    }


def _advanced(floor: SpeechFloor | None, generation: int) -> int:
    if floor is None:
        return generation + 1
    return floor.advance() if floor.admits(generation) else floor.generation


def _suppressed(context: SpeechRuntime) -> bool:
    return context.paused is not None and context.paused()


def _still_current(context: SpeechRuntime, generation: int) -> bool:
    if context.current is not None:
        return context.current()
    floor = context.floor
    return floor is None or floor.admits(generation)


def _speech_bound(context: SpeechRuntime) -> bool:
    return context.bound is None or context.bound()


async def _respond_within(whole: WholeResponder, transcript: str, seconds: float) -> SpokenChunk:
    async with asyncio.timeout(seconds):
        return await whole.respond(transcript)


def _spoken_reply(
    context: SpeechRuntime, reply: SpokenChunk, request_id: str | None
) -> SpokenChunk:
    text = reply.text.strip()
    spoken = (
        text
        if context.sentences is None
        else cap_spoken_reply(text, context.sentences.max_sentences, reply.language)
    )
    if spoken != text:
        context.journal.record(
            "reply_capped",
            source="agent",
            request_id=request_id,
            chars_in=len(text),
            chars_out=len(spoken),
        )
    return SpokenChunk(text=spoken, language=reply.language)


async def _respond_whole(
    context: SpeechRuntime, whole: WholeResponder, transcript: str, generation: int
) -> dict[str, Any]:
    scope = context.scope
    if scope is not None and not context.held:
        record_agent_started(context.journal, scope)
    reply, error = await capture_error(
        lambda: _respond_within(whole, transcript, context.response_timeout_seconds)
    )
    if error is not None:
        if scope is not None:
            record_agent_failed(context.journal, scope)
        return {
            **_whole_update(failure="reply_failed", error=error),
            "speaking_generation": _advanced(context.floor, generation),
        }
    if reply is None:
        return _whole_update(settled=True, silent=True)
    if scope is not None:
        record_agent_finished(context.journal, scope)
    if context.raise_if_failed is not None:
        context.raise_if_failed()
    if not _still_current(context, generation):
        return _whole_update(settled=True)
    request_id = None if scope is None else scope.request_id
    if _suppressed(context):
        context.journal.record(
            "turn_suppressed", source="agent", request_id=request_id, reason="paused"
        )
        return _whole_update(settled=True)
    if not reply.text.strip() or not _speech_bound(context):
        return _whole_update(settled=True, silent=True)
    context.streams.reply = _replay((_spoken_reply(context, reply, request_id),))
    return _whole_update(reply=True)


def _open_reply(context: SpeechRuntime, transcript: str) -> AsyncIterator[SpokenChunk]:
    try:
        return _reply_stream(context, transcript)
    except Exception:
        if context.held and context.scope is not None:
            record_agent_failed(context.journal, context.scope)
        raise


async def respond(state: SpeechState, runtime: Runtime[SpeechRuntime]) -> dict[str, Any]:
    context = runtime.context
    if context.whole is not None:
        return await _respond_whole(
            context, context.whole, state["transcript"], state["speaking_generation"]
        )
    replies = _open_reply(context, state["transcript"])
    scope = context.scope
    if scope is None:
        context.streams.reply = replies
        context.streams.source = replies
        return {"reply": True}
    if not context.held:
        record_agent_started(context.journal, scope)
    context.streams.reply = within_sentence_budget(replies, scope.response_timeout_seconds)
    context.streams.source = replies
    return {"reply": True}


SpeakUpdate = dict[str, int | str | bool | tuple[str, ...] | Exception | None]


def _speak_update(
    generation: int, error: Exception | None, delivered: list[str], *, completed: bool
) -> SpeakUpdate:
    return {
        "speaking_generation": generation,
        "failure": "reply_failed" if error is not None else None,
        "error": error,
        "delivered": tuple(delivered),
        "completed": completed,
    }


@dataclass(frozen=True, slots=True)
class _SpeechEnd:
    error: Exception | None
    completed: bool
    cancelled: bool
    delivered: int


def _journal_turn_end(context: SpeechRuntime, floor: SpeechFloor, end: _SpeechEnd) -> None:
    scope = context.scope
    if scope is not None and end.error is not None:
        record_agent_failed(context.journal, scope)
    elif scope is not None and end.completed:
        record_agent_finished(context.journal, scope)
    if end.cancelled and end.delivered:
        detail, _reason = _drop_outcome(floor)
        record_sentence_dropped(context.journal, scope, sentence_index=end.delivered, detail=detail)


async def _deliver_held(
    replies: AsyncIterator[SpokenChunk], sink: SentenceSink
) -> tuple[bool, Exception | None]:
    _, error = await capture_error(lambda: _deliver(replies, sink))
    if isinstance(error, TurnDropped):
        return True, None
    return False, error


def _journal_held_end(context: SpeechRuntime, error: Exception | None, *, completed: bool) -> None:
    scope = context.scope
    if scope is None:
        return
    if error is not None:
        record_agent_failed(context.journal, scope)
    elif completed:
        record_agent_finished(context.journal, scope)


def _held_generation(floor: SpeechFloor | None, generation: int, *, completed: bool) -> int:
    if floor is None:
        return generation + 1
    if completed and floor.admits(generation):
        return floor.advance()
    return floor.generation


async def _speak_held(
    state: SpeechState, context: SpeechRuntime, reply: AsyncIterator[SpokenChunk]
) -> SpeakUpdate:
    delivered: list[str] = []
    recorder = _RecordingSink(context.sink, delivered)
    try:
        dropped, error = await _deliver_held(reply, recorder)
    except asyncio.CancelledError:
        if delivered and context.drop_detail is not None:
            record_sentence_dropped(
                context.journal,
                context.scope,
                sentence_index=len(delivered),
                detail=context.drop_detail(),
            )
        raise
    finally:
        await _close_stream(context.streams.source, context.faults)
    completed = error is None and not dropped
    if not state.get("agent_journaled"):
        _journal_held_end(context, error, completed=completed)
    generation = _held_generation(context.floor, state["speaking_generation"], completed=completed)
    return _speak_update(generation, error, delivered, completed=completed)


async def speak_reply(state: SpeechState, runtime: Runtime[SpeechRuntime]) -> SpeakUpdate:
    context = runtime.context
    reply = context.streams.reply
    if reply is None:
        raise RuntimeError("speak runs only after respond set a reply")
    if context.held:
        return await _speak_held(state, context, reply)
    floor = context.floor
    generation = state["speaking_generation"]
    agent_journaled = bool(state.get("agent_journaled"))
    delivered: list[str] = []
    recorder = _RecordingSink(context.sink, delivered)
    if floor is None:
        _, error = await capture_error(lambda: _deliver(reply, recorder))
        return _speak_update(generation + 1, error, delivered, completed=error is None)
    if not floor.admits(generation):
        return {
            "speaking_generation": floor.generation,
            "failure": None,
            "delivered": (),
            "completed": False,
        }
    sink = _SupersedableSink(recorder, floor, generation, context, delivered)
    request_id = None if context.scope is None else context.scope.request_id
    held, error = await capture_error(
        lambda: floor.hold(
            _deliver(reply, sink), transcript_id=context.transcript_id, request_id=request_id
        )
    )
    admitted = floor.admits(generation)
    completed = error is None and held is True and admitted
    if not agent_journaled:
        _journal_turn_end(
            context,
            floor,
            _SpeechEnd(
                error=error,
                completed=completed,
                cancelled=held is False,
                delivered=len(delivered),
            ),
        )
    return _speak_update(
        floor.advance() if admitted else floor.generation,
        error,
        delivered,
        completed=completed,
    )


def route_after_respond(state: SpeechState) -> Literal["speak", "failed", "end"]:
    if state.get("failure") is not None:
        return "failed"
    if not state.get("reply"):
        return "end"
    return "speak"


async def speech_failed(state: SpeechState, runtime: Runtime[SpeechRuntime]) -> None:
    context = runtime.context
    if context.scope is not None and state["failure"] == "reply_failed":
        return
    context.journal.record("turn_failed", source="agent", code=state["failure"])


def route_after_speak(state: SpeechState) -> Literal["failed", "end"]:
    return "failed" if state["failure"] is not None else "end"


def build_speech_graph() -> CompiledStateGraph[
    SpeechState, SpeechRuntime, SpeechInput, SpeechState
]:
    builder = StateGraph(SpeechState, input_schema=SpeechInput, context_schema=SpeechRuntime)
    builder.add_node("respond", respond)
    builder.add_node("speak", speak_reply)
    builder.add_node("failed", speech_failed)
    builder.add_edge(START, "respond")
    builder.add_conditional_edges(
        "respond", route_after_respond, {"speak": "speak", "failed": "failed", "end": END}
    )
    builder.add_conditional_edges("speak", route_after_speak, {"failed": "failed", "end": END})
    builder.add_edge("failed", END)
    return builder.compile()
