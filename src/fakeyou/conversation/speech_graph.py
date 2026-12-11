import asyncio
from collections.abc import (
    AsyncIterator,
    Callable,
)
from dataclasses import dataclass, field
from typing import Any, Literal, NotRequired, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.conversation import cap_spoken_reply
from fakeyou.conversation.delivery import LOOKAHEAD_DEPTH, SentenceSink, _deliver
from fakeyou.conversation.draft_runtime import (
    LANGUAGE_NAMES,
    LOOK_SUBJECTS,
    OWNER_CLAIM_NOTE,
    failed_look_note,
    for_reply,
    language_note,
    plan_for,
    plan_notes,
    reading_of,
)
from fakeyou.conversation.floor import SpeechFloor
from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.conversation.sentence_stream import shape_sentences
from fakeyou.conversation.thinking_cue import (
    CueState,
)
from fakeyou.conversation.turn_recovery import (
    TurnScope,
    record_agent_failed,
    record_agent_finished,
    record_agent_started,
    record_drop,
    record_sentence_dropped,
    within_sentence_budget,
)
from fakeyou.conversation.turn_runtime import (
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
    _drop_outcome,
    cancel_speech,
    record_barge_in,
    route_after_ingest,
    route_after_participation,
    take_floor_for_final,
    tool_start_hook,
    turn_drop_outcome,
)
from fakeyou.foundation.protocols import SupportsAclose
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.observability.cleanup import close_safely
from fakeyou.observability.faults import FaultReporter, capture_error
from fakeyou.observability.journal import JournalSink
from fakeyou.speech.contract import (
    PreparedSpeech,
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
]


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
