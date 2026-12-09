import asyncio
import json
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import SessionId, parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.conversation.session import SessionConfig
from fakeyou.observability.journal import journal_path
from fakeyou.persistence.record import meeting_record_path
from fakeyou.replay.fixture import load_fixture
from fakeyou.replay.harness import (
    RecordedBehavior,
    ReplayOptions,
    ReplayResult,
    recorded_behavior,
    replay_session,
)
from fakeyou.replay.virtual_time import VirtualTimeLoop

SESSION_FILE_NAME = "session.json"


@dataclass(frozen=True, slots=True)
class ReplaySource:
    journal_dir: Path
    record_dir: Path


def replay_meeting(
    meeting_id: SessionId,
    *,
    settings: Settings,
    source: ReplaySource,
    out: Path | None = None,
    reply_latency_scale: float = 1.0,
) -> ReplayResult:
    record = meeting_record_path(source.record_dir, meeting_id)
    journal = journal_path(source.journal_dir, meeting_id)
    if not (journal.exists() and record.exists()):
        raise FakeYouError(ErrorCode.REPLAY_SESSION_MISSING, meeting_id=meeting_id)
    fixture = load_fixture(journal, record)
    session = record.parent / SESSION_FILE_NAME
    behavior = recorded_behavior(session) if session.exists() else RecordedBehavior()
    config = SessionConfig(
        owner_id=parse_session_id(behavior.owner_id, field="owner_id"),
        twin_id=parse_session_id(behavior.twin_id, field="twin_id"),
        meeting_id=meeting_id,
        link="https://meet.google.com/replay-only",
        twin_name=behavior.twin_names[0] if behavior.twin_names else settings.identity.twin_name,
        participant_policy_enabled=behavior.participant_policy_enabled,
        participation_level=behavior.participation_level,
        conversation=settings.conversation,
    )
    with tempfile.TemporaryDirectory() as scratch:
        options = ReplayOptions(
            Path(scratch) / "record.jsonl", behavior, reply_latency_scale=reply_latency_scale
        )
        with asyncio.Runner(loop_factory=VirtualTimeLoop) as runner:
            result = runner.run(replay_session(fixture, settings, config, options))
    if out is not None:
        out.write_text(
            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in result.rows),
            encoding="utf-8",
        )
    return result


def replay_report(meeting_id: str, result: ReplayResult) -> dict[str, object]:
    comparison = result.comparison
    return {
        "meeting_id": meeting_id,
        "passed": comparison.passed,
        "comparable": comparison.comparable,
        "gated": [asdict(check) for check in comparison.gated()],
        "reported": [asdict(check) for check in comparison.reported()],
    }
