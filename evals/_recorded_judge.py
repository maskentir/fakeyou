import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from fakeyou.config.settings import GoogleReply, Settings
from fakeyou.conversation.participation_graph import JudgeThresholds, decision_of
from fakeyou.conversation.turn_judge import JudgeWindow, TurnJudge, TurnJudgement, WindowSource
from fakeyou.foundation.participation import is_vocative, mentions_whole_phrase
from fakeyou.foundation.transcript import EventSource, TranscriptEvent
from fakeyou.orchestration.assembly import build_turn_judge
from fakeyou.persistence.record import RecordEntry, TranscriptEntry, load_meeting_record

SESSIONS = ("di3-live-3", "di3-live-4")
GEMINI_JUDGE_MODEL = "gemini-3.1-flash-lite"
REGRESSION_TEXTS = frozenset(
    {
        "Hello, Fakeyou Twin DI3 AI.",
        "Uh hello Fakeyou Twin DI3 AI.",
        "Hello Fakeyou Twin DI3 AI. Or hello Harun.",
    }
)
RAW_ACTION_MAP = {"reply": "reply", "clarify": "clarify", "stay_silent": "silent"}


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
    addressed: bool
    is_regression: bool = False


@dataclass(frozen=True, slots=True)
class RecordedIdentity:
    twin_names: tuple[str, ...]
    owner_names: tuple[str, ...]
    addressing_names: tuple[str, ...]
    participant_policy: bool


def _identity(base: Path, session: str) -> RecordedIdentity:
    roster = "Fakeyou Twin DI-3"
    display = "Harun Nur Rasyid"
    owner = "Harun Nur Rasyid"
    policy = True
    path = base / "meetings" / session / "session.json"
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        roster = str(data.get("twin_name") or roster)
        persona = data.get("persona") or {}
        display = str(persona.get("display_name") or display)
        owner = str(persona.get("owner_name") or owner)
        policy = bool(data.get("participant_policy_enabled", policy))
    twin_names = tuple(dict.fromkeys(name for name in (roster, display) if name))
    owner_names = (owner,) if owner else ()
    addressing = tuple(dict.fromkeys((*twin_names, *owner_names)))
    return RecordedIdentity(twin_names, owner_names, addressing, policy)


def _addressed(text: str, identity: RecordedIdentity) -> bool:
    if identity.participant_policy:
        return is_vocative(text, identity.addressing_names)
    return any(mentions_whole_phrase(text, name) for name in identity.addressing_names)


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


def load_recorded_turns(
    session: str, root: Path | None = None, *, window_lines: int = 8
) -> tuple[list[RecordedTurn], int, RecordedIdentity]:
    base = root or recordings_root()
    entries = load_meeting_record(base / "meetings" / session / "record.jsonl")
    journal = [
        json.loads(line)
        for line in (base / "journals" / f"{session}.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    identity = _identity(base, session)
    decided = {
        row["transcript_id"]: row
        for row in journal
        if row.get("event") == "policy_decided" and row.get("decision_source") == "judge"
    }
    turns: list[RecordedTurn] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, TranscriptEntry) or entry.source != "meeting_audio":
            continue
        row = decided.get(entry.id)
        if row is None:
            continue
        source = WindowSource(
            _History(tuple(entries[:index])),
            window_lines=window_lines,
            twin_names=identity.twin_names,
            owner_names=identity.owner_names,
        )
        turns.append(
            RecordedTurn(
                session=session,
                transcript_id=entry.id,
                text=entry.text,
                recorded_action=str(row["action"]),
                recorded_reason=str(row["reason"]),
                window=source.for_final(_event(entry), twin_speaking=False, purpose="final"),
                addressed=_addressed(entry.text, identity),
                is_regression=entry.text in REGRESSION_TEXTS,
            )
        )
    recovered = {turn.transcript_id for turn in turns}
    dropped = sum(1 for transcript_id in decided if transcript_id not in recovered)
    return turns, dropped, identity


def _gemini_settings(settings: Settings) -> Settings:
    role = settings.debrief
    if not isinstance(role, GoogleReply):
        raise TypeError("the debrief role is not a Google role to borrow for the Gemini judge")
    gemini_role = role.model_copy(
        update={"model": GEMINI_JUDGE_MODEL, "reasoning_effort": "minimal"}
    )
    return settings.model_copy(
        update={"turn_judge": settings.turn_judge.model_copy(update={"model": gemini_role})}
    )


def _thresholds(settings: Settings) -> JudgeThresholds:
    return JudgeThresholds(
        reply=settings.turn_judge.reply_threshold,
        clarify=settings.turn_judge.clarify_threshold,
        barge_in=settings.turn_judge.barge_in_threshold,
        unnamed_reply=settings.turn_judge.unnamed_reply_threshold,
    )


def _verdict_view(
    judgement: TurnJudgement, thresholds: JudgeThresholds, turn: RecordedTurn
) -> dict[str, object]:
    decision = decision_of(
        judgement,
        thresholds,
        named=turn.addressed,
        sole_human_responder=turn.window.sole_human_responder,
        twin_busy=turn.window.twin_speaking,
    )
    return {
        "action": judgement.action,
        "addressee": judgement.addressee,
        "confidence": judgement.confidence,
        "decision": decision.decision,
        "reason": decision.reason_code,
    }


def _build_judges(
    settings: Settings, identity: RecordedIdentity
) -> tuple[dict[str, TurnJudge | None], dict[str, str]]:
    judges: dict[str, TurnJudge | None] = {}
    errors: dict[str, str] = {}
    for name, candidate_settings in (
        ("openai", settings),
        ("gemini", None),
    ):
        try:
            resolved = candidate_settings or _gemini_settings(settings)
            judges[name] = build_turn_judge(
                resolved,
                identity.twin_names,
                owner_names=identity.owner_names,
            )
        except Exception as error:
            errors[name] = type(error).__name__
            judges[name] = None
    return judges, errors


async def _evaluate_turn(
    turn: RecordedTurn,
    judges: dict[str, TurnJudge | None],
    thresholds: JudgeThresholds,
) -> dict[str, dict[str, object]]:
    views: dict[str, dict[str, object]] = {}
    for name, judge in judges.items():
        if judge is None:
            views[name] = {"error": "unavailable"}
            continue
        try:
            judgement = await judge.judge(turn.window)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            views[name] = {"error": type(error).__name__}
            continue
        views[name] = _verdict_view(judgement, thresholds, turn)
    return views


async def compare_recorded_judges(
    settings: Settings | None = None, root: Path | None = None
) -> dict[str, object]:
    settings = settings or Settings()
    thresholds = _thresholds(settings)
    sessions: dict[str, object] = {}
    regression: list[dict[str, object]] = []
    construction_errors: dict[str, str] = {}
    identities: dict[str, object] = {}
    judge_labels: dict[str, object] = {
        "gemini": GEMINI_JUDGE_MODEL,
        "configured": (settings.turn_judge.model or settings.reply).model,
    }
    for session in SESSIONS:
        turns, dropped, identity = load_recorded_turns(
            session, root, window_lines=settings.turn_judge.window_lines
        )
        identities[session] = {
            "twin_names": list(identity.twin_names),
            "owner_names": list(identity.owner_names),
            "participant_policy": identity.participant_policy,
        }
        judges, errors = _build_judges(settings, identity)
        construction_errors.update({f"{session}:{name}": kind for name, kind in errors.items()})
        stats: dict[str, Counter[str]] = {name: Counter() for name in judges}
        for turn in turns:
            views = await _evaluate_turn(turn, judges, thresholds)
            for name, view in views.items():
                stats[name]["calls"] += 1
                if view.get("error"):
                    stats[name]["errors"] += 1
                else:
                    if RAW_ACTION_MAP.get(str(view["action"])) == turn.recorded_action:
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
            "dropped_judge_decisions": dropped,
            "models": {name: dict(counter) for name, counter in stats.items()},
        }
    return {
        "sessions": sessions,
        "regression_turns": regression,
        "judges": judge_labels,
        "construction_errors": construction_errors,
        "identities": identities,
        "presence": "unknown (not reconstructed per turn)",
    }
