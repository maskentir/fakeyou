from datetime import UTC, datetime

from fakeyou.conversation.draft_runtime import (
    _NO_THRESHOLDS,
    _drop_draft,
    _start_draft,
    plan_for,
    reading_of,
)
from fakeyou.conversation.fast_path import fast_path_speak
from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    DecisionSource,
    ParticipationRuntime,
    ParticipationState,
    ParticipationVerdict,
    participate,
)
from fakeyou.conversation.speech_assembly import (
    MAX_PENDING_PLANS,
    _record_plan,
)
from fakeyou.conversation.turn_judge import JudgeWindow
from fakeyou.conversation.turn_runtime import (
    _ADMITTED,
    TurnContext,
    TurnGraphState,
    _advance_admitted,
    _busy,
    _move_phase,
    take_floor_for_final,
)
from fakeyou.foundation.transcript import TranscriptEvent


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
        fast = (
            window is not None
            and bool(getattr(runtime, "fast_path_admission", False))
            and not _busy(runtime)
            and fast_path_speak(
                window.latest.text,
                names_twin=window.names_twin,
                twin_speaking=window.twin_speaking,
            )
        )
        result: ParticipationVerdict
        decision: ParticipationDecision | DecisionSource | None
        if fast:
            decision = ParticipationDecision(
                decision="speak", confidence=1.0, reason_code="fast_path", addressee="twin"
            )
            result = {"last_participation": decision, "decision_source": "fast_path"}
            runtime.journal.record(
                "fast_path_decided",
                source="agent",
                fast_speak=True,
                judge_speak=None,
                agree=None,
            )
        else:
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
                    twin_busy=_busy(runtime)
                    or (judging is not None and runtime.speaker.is_speaking),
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
