import asyncio
import json
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, Protocol, TypedDict

from fakeyou.conversation.floor import ActiveSpeech, SpeechFloor
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
    TurnJudging,
)
from fakeyou.conversation.reply_draft import (
    HeldEffects,
    ReplyDrafts,
)
from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.conversation.thinking_cue import (
    ThinkingCue,
)
from fakeyou.conversation.turn_judge import JudgeWindow
from fakeyou.conversation.turn_queue import (
    AdmittedFinals,
    BargeLatch,
    PendingFinals,
    TurnEvent,
)
from fakeyou.conversation.turn_recovery import (
    TurnRecovery,
    turn_request_id,
)
from fakeyou.foundation.participation import ParticipationContext
from fakeyou.foundation.publication import StateProvenance
from fakeyou.foundation.resources import read_package_text
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.observability.faults import FaultReporter
from fakeyou.observability.journal import JournalSink
from fakeyou.session.commands import CommandOutcome, CommandSpec
from fakeyou.session.facts import StateQuestion
from fakeyou.session.intent import Reading
from fakeyou.session.planner import TurnPlan
from fakeyou.session.policy import Channel
from fakeyou.speech.contract import (
    PreparedSpeech,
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
