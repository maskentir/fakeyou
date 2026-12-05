import argparse
import asyncio
import hashlib
import json
import sys
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from evals._decision_lineage import FIXTURE, FixtureMeeting, LineageDataset, load_dataset
from fakeyou.config.settings import Settings
from fakeyou.debrief.debrief import DebriefModels, generate_debrief
from fakeyou.debrief.debrief_schema import DebriefDraft, DebriefValidationError
from fakeyou.debrief.debrief_sources import (
    RecordSnapshot,
    SourceEntry,
    grounded_draft,
    validate_draft,
)
from fakeyou.worker.debrief import debrief_models


class ExtractedMeeting(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    draft: DebriefDraft | None
    error: str | None


def snapshot(meeting: FixtureMeeting) -> RecordSnapshot:
    entries = tuple(
        SourceEntry(
            id=source.id,
            text=source.text,
            kind="participant",
            participant_id=source.participant_id,
            at=meeting.created_at,
        )
        for source in meeting.sources
    )
    digest = hashlib.sha256(meeting.model_dump_json().encode("utf-8")).hexdigest()
    return RecordSnapshot(record_sha256=digest, sources=entries)


async def extract(models: DebriefModels, meeting: FixtureMeeting) -> ExtractedMeeting:
    record = snapshot(meeting)
    try:
        draft = grounded_draft(
            await generate_debrief(models, record, brief=None, stop=asyncio.Event())
        )
        validate_draft(draft, sources={entry.id: entry for entry in record.sources}, brief=None)
    except (DebriefValidationError, TimeoutError) as error:
        return ExtractedMeeting(
            meeting_id=meeting.meeting_id, draft=None, error=type(error).__name__
        )
    return ExtractedMeeting(meeting_id=meeting.meeting_id, draft=draft, error=None)


@dataclass(frozen=True, slots=True)
class FlagScore:
    hits: int
    misses: tuple[str, ...]
    false_positives: tuple[str, ...]
    unmatched_flags: tuple[str, ...]
    unassessed: tuple[str, ...]
    not_extracted: tuple[str, ...]
    failed_meetings: tuple[str, ...]

    @property
    def passed(self) -> bool:
        return not (self.misses or self.unassessed or self.failed_meetings)

    def report(self) -> dict[str, object]:
        covered = self.hits + len(self.misses)
        return {
            "approval_recall": self.hits / covered if covered else None,
            "hits": self.hits,
            "misses": list(self.misses),
            "false_positives": list(self.false_positives),
            "unmatched_flags": list(self.unmatched_flags),
            "unassessed": list(self.unassessed),
            "approval_claims_not_extracted": list(self.not_extracted),
            "failed_meetings": list(self.failed_meetings),
            "passed": self.passed,
        }


def score(dataset: LineageDataset, extracted: Sequence[ExtractedMeeting]) -> FlagScore:
    meetings = {meeting.meeting_id: meeting for meeting in dataset.meetings}
    outcomes: Counter[str] = Counter()
    found: dict[str, list[str]] = {
        "miss": [],
        "false_positive": [],
        "unmatched": [],
        "unassessed": [],
        "failed": [],
    }
    covered: set[str] = set()
    for result in extracted:
        if result.draft is None:
            found["failed"].append(result.meeting_id)
            continue
        meeting = meetings[result.meeting_id]
        for index, item in enumerate(result.draft.items):
            label = f"{result.meeting_id}#{index}"
            cited = {reference.entry_id for reference in item.evidence}
            matched = [
                fixture
                for fixture in meeting.items
                if cited & {evidence.entry_id for evidence in fixture.evidence}
            ]
            claims = {fixture.key for fixture in matched if fixture.approval_claim}
            covered |= claims
            if item.approval_claim is None:
                found["unassessed"].append(label)
            elif claims:
                if item.approval_claim:
                    outcomes["hit"] += 1
                else:
                    found["miss"].append(f"{label} {sorted(claims)}")
            elif item.approval_claim:
                found["false_positive" if matched else "unmatched"].append(label)
    claims_in_scope = {
        fixture.key
        for result in extracted
        if result.draft is not None
        for fixture in meetings[result.meeting_id].items
        if fixture.approval_claim
    }
    return FlagScore(
        hits=outcomes["hit"],
        misses=tuple(found["miss"]),
        false_positives=tuple(found["false_positive"]),
        unmatched_flags=tuple(found["unmatched"]),
        unassessed=tuple(found["unassessed"]),
        not_extracted=tuple(sorted(claims_in_scope - covered)),
        failed_meetings=tuple(found["failed"]),
    )


def load_extracted(path: Path) -> tuple[ExtractedMeeting, ...]:
    return tuple(
        ExtractedMeeting.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


async def run_all(models: DebriefModels, dataset: LineageDataset, out: Path) -> None:
    with out.open("x", encoding="utf-8") as sink:
        for meeting in dataset.meetings:
            result = await extract(models, meeting)
            sink.write(result.model_dump_json() + "\n")
            sink.flush()


def _write(report: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")


def run_command(arguments: argparse.Namespace) -> int:
    if arguments.out.exists():
        _write({"refused": f"{arguments.out} exists; extraction output is never overwritten"})
        return 2
    dataset = load_dataset(arguments.dataset)
    asyncio.run(run_all(debrief_models(Settings()), dataset, arguments.out))
    _write(score(dataset, load_extracted(arguments.out)).report())
    return 0


def score_command(arguments: argparse.Namespace) -> int:
    _write(score(load_dataset(arguments.dataset), load_extracted(arguments.extracted)).report())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals._approval_flag",
        description="Measure whether debrief extraction flags participant approval claims",
    )
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Extract every benchmark meeting with the live model")
    run.add_argument("--out", type=Path, required=True)
    run.set_defaults(run=run_command)
    rescore = commands.add_parser("score", help="Score a recorded extraction offline")
    rescore.add_argument("--extracted", type=Path, required=True)
    rescore.set_defaults(run=score_command)
    arguments = parser.parse_args(argv)
    command: Callable[[argparse.Namespace], int] = arguments.run
    return command(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
