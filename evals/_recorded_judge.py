import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from fakeyou.config.settings import GoogleReply, Settings
from fakeyou.conversation.participation_graph import JudgeThresholds, decision_of
from fakeyou.conversation.turn_judge import JudgeWindow, TurnJudgement, WindowSource
from fakeyou.foundation.transcript import EventSource, TranscriptEvent
from fakeyou.orchestration.assembly import build_turn_judge
from fakeyou.persistence.record import RecordEntry, TranscriptEntry, load_meeting_record

SESSIONS = ("di3-live-3", "di3-live-4")
TWIN_NAMES = ("Fakeyou Twin DI-3", "Fakeyou", "Harun")
OWNER_NAMES = ("Harun Nur Rasyid", "Harun")
GEMINI_JUDGE_MODEL = "gemini-3.1-flash-lite"
REGRESSION_HEARD = frozenset(
    {
        "Hello, Fakeyou Twin DI-3 AI.",
        "Uh hello Fakeyou Twin DI-3 AI.",
        "Hello Fakeyou Twin DI3 AI. Or hello Harun.",
    }
)


class _History:
    def __init__(self, entries: tuple[RecordEntry, ...]) -> None:
        self._entries = entries

    def entries(self) -> tuple[RecordEntry, ...]:
        return self._entries


@dataclass(frozen=True, slots=True)
class RecordedTurn:
    session: str
    transcript_id: str
    text: str
    recorded_action: str
    recorded_reason: str
    window: JudgeWindow
    is_regression: bool = False


def _event(entry: TranscriptEntry) -> TranscriptEvent:
    return TranscriptEvent(
        id=entry.id,
        timestamp=entry.spoken_at,
        source=cast(EventSource, entry.source),
        text=entry.text,
        finalized=True,
        participant_id=entry.participant_id,
        speaker_evidence_id=entry.speaker_evidence_id,
        stream_id=entry.stream_id,
        capture_ms=entry.capture_ms,
        display_claim=entry.display_claim,
        voice_clusters=entry.voice_clusters,
    )


def recordings_root() -> Path:
    return Path(".runtime/audio")


def load_recorded_turns(session: str, root: Path | None = None) -> list[RecordedTurn]:
    base = root or recordings_root()
    entries = load_meeting_record(base / "meetings" / session / "record.jsonl")
    journal = [
        json.loads(line)
        for line in (base / "journals" / f"{session}.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    decided = {
        row["transcript_id"]: row
        for row in journal
        if row.get("event") == "policy_decided" and row.get("decision_source") == "judge"
    }
    regression_ids = {
        row["transcript_id"]
        for row in journal
        if row.get("event") == "policy_decided" and row.get("heard") in REGRESSION_HEARD
    }
    source = WindowSource(
        _History(tuple(entries)),
        window_lines=8,
        twin_names=TWIN_NAMES,
        owner_names=OWNER_NAMES,
    )
    turns: list[RecordedTurn] = []
    for entry in entries:
        if not isinstance(entry, TranscriptEntry) or entry.source != "meeting_audio":
            continue
        row = decided.get(entry.id)
        if row is None:
            continue
        turns.append(
            RecordedTurn(
                session=session,
                transcript_id=entry.id,
                text=entry.text,
                recorded_action=str(row["action"]),
                recorded_reason=str(row["reason"]),
                window=source.for_final(_event(entry), twin_speaking=False, purpose="final"),
                is_regression=entry.id in regression_ids,
            )
        )
    return turns


def _gemini_settings(settings: Settings) -> Settings:
    role = settings.debrief
    if not isinstance(role, GoogleReply):
        raise TypeError("the debrief role is not a Google role to borrow for the Gemini judge")
    gemini_role = role.model_copy(update={"model": GEMINI_JUDGE_MODEL})
    return settings.model_copy(
        update={"turn_judge": settings.turn_judge.model_copy(update={"model": gemini_role})}
    )


def _thresholds(settings: Settings) -> JudgeThresholds:
    return JudgeThresholds(
        reply=settings.turn_judge.reply_threshold,
        clarify=settings.turn_judge.clarify_threshold,
        unnamed_reply=settings.turn_judge.unnamed_reply_threshold,
    )


def _verdict_view(
    judgement: TurnJudgement | None, thresholds: JudgeThresholds, window: JudgeWindow
) -> dict[str, object]:
    if judgement is None:
        return {"error": "judge_failed"}
    decision = decision_of(
        judgement,
        thresholds,
        named=window.names_twin,
        sole_human_responder=window.sole_human_responder,
        twin_busy=window.twin_speaking,
    )
    return {
        "action": judgement.action,
        "addressee": judgement.addressee,
        "confidence": judgement.confidence,
        "decision": decision.decision,
        "reason": decision.reason_code,
    }


async def compare_recorded_judges(
    settings: Settings | None = None, root: Path | None = None
) -> dict[str, object]:
    settings = settings or Settings()
    thresholds = _thresholds(settings)
    judges = {
        "openai": build_turn_judge(settings, TWIN_NAMES, owner_names=OWNER_NAMES),
        "gemini": build_turn_judge(_gemini_settings(settings), TWIN_NAMES, owner_names=OWNER_NAMES),
    }
    sessions: dict[str, object] = {}
    regression: list[dict[str, object]] = []
    for session in SESSIONS:
        turns = load_recorded_turns(session, root)
        stats: dict[str, Counter[str]] = {name: Counter() for name in judges}
        for turn in turns:
            for name, judge in judges.items():
                if judge is None:
                    stats[name]["unavailable"] += 1
                    continue
                try:
                    judgement = await judge.judge(turn.window)
                    view = _verdict_view(judgement, thresholds, turn.window)
                except Exception as error:
                    view = {"error": type(error).__name__}
                stats[name]["calls"] += 1
                if view.get("error"):
                    stats[name]["errors"] += 1
                else:
                    if view["action"] == turn.recorded_action:
                        stats[name]["raw_agrees"] += 1
                    mapped = "reply" if view["decision"] == "speak" else view["decision"]
                    if mapped == turn.recorded_action:
                        stats[name]["decision_agrees"] += 1
                if turn.is_regression:
                    regression.append(
                        {
                            "session": session,
                            "text": turn.text,
                            "recorded_action": turn.recorded_action,
                            "recorded_reason": turn.recorded_reason,
                            "model": name,
                            "verdict": view,
                        }
                    )
        sessions[session] = {
            "turns": len(turns),
            "models": {name: dict(counter) for name, counter in stats.items()},
        }
    return {
        "sessions": sessions,
        "regression_turns": regression,
        "judges": {
            "openai": getattr(settings.reply, "model", None),
            "gemini": GEMINI_JUDGE_MODEL,
        },
        "identity_assumptions": {"twin_names": list(TWIN_NAMES), "owner_names": list(OWNER_NAMES)},
    }
