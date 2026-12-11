from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast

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
    failed_look_note,
    for_reply,
    language_note,
    plan_for,
    plan_notes,
    reading_of,
)
from fakeyou.conversation.fast_path import fast_path_speak
from fakeyou.conversation.floor import interrupt_speech
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
    ParticipationRuntime,
    ParticipationState,
    participate,
)
from fakeyou.conversation.speech_assembly import (
    MAX_PENDING_PLANS,
    UNJUDGED_EVIDENCE,
    Farewell,
    TurnSink,
    _chat_reading,
    _cue_blocker,
    _record_plan,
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
from fakeyou.conversation.turn_judge import JudgeWindow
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
    _advance_admitted,
    _busy,
    _move_phase,
    cancel_speech,
    record_barge_in,
    route_after_ingest,
    route_after_participation,
    take_floor_for_final,
    tool_start_hook,
    turn_drop_outcome,
)
from fakeyou.foundation.transcript import TranscriptEvent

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
]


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
