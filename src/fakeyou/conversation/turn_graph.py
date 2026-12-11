from dataclasses import dataclass
from typing import cast

from fakeyou.conversation.delivery import LOOKAHEAD_DEPTH, SentenceSink
from fakeyou.conversation.draft_runtime import (
    INTERIM_DRAFT_MIN_WORDS,
    LANGUAGE_NAMES,
    LOOK_SUBJECTS,
    OWNER_CLAIM_NOTE,
    _start_interim_draft,
    failed_look_note,
    for_reply,
    language_note,
    plan_for,
    plan_notes,
    reading_of,
)
from fakeyou.conversation.floor import interrupt_speech
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
)
from fakeyou.conversation.participation_runtime import (
    _admit_final,
    _final_of,
    _participate,
    _prefetch_judgement,
    ingest_turn,
    record_turn_failure,
)
from fakeyou.conversation.speech_assembly import (
    MAX_PENDING_PLANS,
    UNJUDGED_EVIDENCE,
    Farewell,
    TurnSink,
    _chat_reading,
    _cue_blocker,
    _speak_gated_opener,
    act_first,
    answer_state,
    drain_turns,
    recover_turn,
    run_deferred_turn,
    with_evidence,
)
from fakeyou.conversation.speech_graph import (
    ReplyStreams,
    SpeakUpdate,
    SpeechGraph,
    SpeechInput,
    SpeechRuntime,
    SpeechState,
    TurnDropped,
    build_speech_graph,
    respond,
    route_after_respond,
    route_after_speak,
    speak_reply,
    speech_failed,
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
    cancel_speech,
    record_barge_in,
    route_after_ingest,
    route_after_participation,
    take_floor_for_final,
    tool_start_hook,
    turn_drop_outcome,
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
    "Farewell",
    "UNJUDGED_EVIDENCE",
    "TurnSink",
    "drain_turns",
    "MAX_PENDING_PLANS",
    "act_first",
    "answer_state",
    "with_evidence",
    "run_deferred_turn",
    "_chat_reading",
    "_cue_blocker",
    "_speak_gated_opener",
    "recover_turn",
    "ingest_turn",
    "record_turn_failure",
    "_final_of",
]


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
