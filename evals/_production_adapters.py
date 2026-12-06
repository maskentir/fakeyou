import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from pathlib import Path
from typing import Literal

from langchain_core.callbacks import get_usage_metadata_callback
from pydantic import BaseModel, ConfigDict

from evals._decision_lineage import (
    FIXTURE,
    FixtureMeeting,
    LineageDataset,
    load_dataset,
    load_split,
)
from evals._lineage_classifier import (
    CassetteEntry,
    Pricing,
    ReplayProvider,
    load_plan,
    pilot_scope,
    replay_report,
    spend,
)
from fakeyou.config.settings import Settings
from fakeyou.debrief.approval_backfill import (
    ApprovalBackfillRefused,
    ApprovalRequest,
    approval_request,
    parse_assessments,
)
from fakeyou.debrief.debrief_schema import DebriefItem, EvidenceRef
from fakeyou.orchestration.lineage_models import ChatApprovalModel, ChatLineageModel
from fakeyou.orchestration.providers import create_debrief_chat_model

FIXTURES = Path(__file__).parent / "fixtures"
PILOT = FIXTURES / "lineage-pilot-5"
PILOT_PLAN = FIXTURES / "decision-lineage-pilot-5.json"
CLASSIFIER_SPEND_CAP_USD = 0.60
BACKFILL_SPEND_CAP_USD = 0.40
MAX_INVALID_OUTPUT_RATE = 0.10
MAX_BACKFILL_FALSE_POSITIVES = 3

_STRICT = ConfigDict(extra="forbid", frozen=True)


class Usage(BaseModel):
    model_config = _STRICT

    input_tokens: int
    output_tokens: int


class SpendCapReachedError(RuntimeError):
    pass


class UsageUnknownError(RuntimeError):
    pass


class BackfillRecord(BaseModel):
    model_config = _STRICT

    meeting_id: str
    response: str
    input_tokens: int
    output_tokens: int


async def measured(call: Callable[[], Awaitable[str]]) -> tuple[str, Usage]:
    with get_usage_metadata_callback() as usage:
        raw = await call()
    totals = list(usage.usage_metadata.values())
    if not totals:
        raise UsageUnknownError("the provider reported no token usage")
    return raw, Usage(
        input_tokens=sum(item["input_tokens"] for item in totals),
        output_tokens=sum(item["output_tokens"] for item in totals),
    )


class Ledger:
    def __init__(self, pricing: Pricing, cap_usd: float) -> None:
        self._pricing = pricing
        self._cap = cap_usd
        self.spent = 0.0

    def check(self) -> None:
        if self.spent >= self._cap:
            raise SpendCapReachedError(f"spend {self.spent:.4f} reached the cap {self._cap}")

    def charge(self, usage: Usage) -> None:
        self.spent += spend(self._pricing, usage.input_tokens, usage.output_tokens)


async def record_classifier(model: ChatLineageModel, out: Path) -> float:
    plan = load_plan(PILOT_PLAN)
    _pairs, calls = pilot_scope(
        load_dataset(PILOT / "dataset.json"), plan, load_split(PILOT / "split.json")
    )
    ledger = Ledger(plan.pricing, CLASSIFIER_SPEND_CAP_USD)
    with out.open("x", encoding="utf-8") as sink:
        for index, call in enumerate(calls):
            ledger.check()
            request = call.request
            raw, usage = await measured(partial(model.classify, request))
            ledger.charge(usage)
            entry = CassetteEntry(
                request_digest=request.digest(plan.model),
                model=plan.model,
                prompt_version=request.prompt_version,
                response=raw,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                call=index,
                attempt=1,
            )
            sink.write(entry.model_dump_json() + "\n")
            sink.flush()
    return ledger.spent


def debrief_items(meeting: FixtureMeeting) -> tuple[DebriefItem, ...]:
    return tuple(
        DebriefItem(
            kind=item.kind,
            text=item.text,
            status=item.status,
            evidence=tuple(
                EvidenceRef(entry_id=ref.entry_id, quote=ref.quote) for ref in item.evidence
            ),
            assignee_claim=item.assignee_claim,
            due_text=item.due_text,
        )
        for item in meeting.items
    )


def backfill_request(meeting: FixtureMeeting) -> ApprovalRequest:
    return approval_request(debrief_items(meeting))


async def record_backfill(model: ChatApprovalModel, dataset: LineageDataset, out: Path) -> float:
    ledger = Ledger(load_plan(PILOT_PLAN).pricing, BACKFILL_SPEND_CAP_USD)
    with out.open("x", encoding="utf-8") as sink:
        for meeting in dataset.meetings:
            ledger.check()
            request = backfill_request(meeting)
            raw, usage = await measured(partial(model.assess, request))
            ledger.charge(usage)
            record = BackfillRecord(
                meeting_id=meeting.meeting_id,
                response=raw,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
            )
            sink.write(record.model_dump_json() + "\n")
            sink.flush()
    return ledger.spent


def load_backfill(path: Path) -> tuple[BackfillRecord, ...]:
    return tuple(
        BackfillRecord.model_validate_json(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    )


def backfill_report(
    dataset: LineageDataset, records: Sequence[BackfillRecord], pricing: Pricing
) -> dict[str, object]:
    meetings = {meeting.meeting_id: meeting for meeting in dataset.meetings}
    hits: list[str] = []
    misses: list[str] = []
    false_positives: list[str] = []
    refused: dict[str, str] = {}
    for record in records:
        meeting = meetings[record.meeting_id]
        try:
            flags = parse_assessments(backfill_request(meeting), record.response)
        except ApprovalBackfillRefused as refusal:
            refused[record.meeting_id] = refusal.reason
            continue
        for position, item in enumerate(meeting.items):
            flagged = flags[f"item-{position}"]
            if item.approval_claim and flagged:
                hits.append(item.key)
            elif item.approval_claim:
                misses.append(item.key)
            elif flagged:
                false_positives.append(item.key)
    unanswered = sorted(meetings.keys() - {record.meeting_id for record in records})
    annotated = sum(
        1 for meeting in dataset.meetings for item in meeting.items if item.approval_claim
    )
    input_tokens = sum(record.input_tokens for record in records)
    output_tokens = sum(record.output_tokens for record in records)
    return {
        "meetings": len(meetings),
        "calls": len(records),
        "annotated_approval_claims": annotated,
        "hits": len(hits),
        "misses": sorted(misses),
        "false_positives": sorted(false_positives),
        "refused": dict(sorted(refused.items())),
        "unanswered": unanswered,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "spend_usd": round(spend(pricing, input_tokens, output_tokens), 6),
        "passed": not (misses or refused or unanswered)
        and len(false_positives) <= MAX_BACKFILL_FALSE_POSITIVES,
    }


def classifier_report(cassette: Path) -> dict[str, object]:
    report = replay_report(
        load_dataset(PILOT / "dataset.json"),
        load_plan(PILOT_PLAN),
        ReplayProvider.load(cassette),
        split=load_split(PILOT / "split.json"),
    )
    pipeline = report["pipeline"]
    assert isinstance(pipeline, dict)
    calls = pipeline["calls"]
    invalid = pipeline["invalid_output_calls"]
    return {
        "calls": calls,
        "invalid_output_calls": invalid,
        "failed_calls": pipeline["failed_calls"],
        "stop": pipeline["stop"],
        "spend_usd": pipeline["spend_usd"],
        "passed": bool(calls)
        and pipeline["stop"] == "completed"
        and invalid <= MAX_INVALID_OUTPUT_RATE * calls,
        "diagnostic_gate_failures": report["gate_failures"],
        "diagnostic_confusion": report["confusion"],
    }


Check = Literal["classifier", "backfill"]


def _write(report: object) -> None:
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True) + "\n")


def run_command(arguments: argparse.Namespace) -> int:
    out: Path = arguments.out
    if out.exists():
        _write({"refused": f"{out} exists; live output is never overwritten"})
        return 2
    model = create_debrief_chat_model(Settings())
    if arguments.check == "classifier":
        spent = asyncio.run(record_classifier(ChatLineageModel(model), out))
        _write({"recorded_spend_usd": round(spent, 6), **classifier_report(out)})
        return 0
    dataset = load_dataset(arguments.dataset)
    spent = asyncio.run(record_backfill(ChatApprovalModel(model), dataset, out))
    report = backfill_report(dataset, load_backfill(out), load_plan(PILOT_PLAN).pricing)
    _write({"recorded_spend_usd": round(spent, 6), **report})
    return 0


def score_command(arguments: argparse.Namespace) -> int:
    if arguments.check == "classifier":
        _write(classifier_report(arguments.recorded))
        return 0
    dataset = load_dataset(arguments.dataset)
    _write(
        backfill_report(dataset, load_backfill(arguments.recorded), load_plan(PILOT_PLAN).pricing)
    )
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals._production_adapters",
        description="Check the production lineage and approval adapters against live Gemini",
    )
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="Call the live model through the production adapter")
    run.add_argument("check", choices=["classifier", "backfill"])
    run.add_argument("--out", type=Path, required=True)
    run.set_defaults(run=run_command)
    rescore = commands.add_parser("score", help="Score a recorded run offline")
    rescore.add_argument("check", choices=["classifier", "backfill"])
    rescore.add_argument("--recorded", type=Path, required=True)
    rescore.set_defaults(run=score_command)
    arguments = parser.parse_args(argv)
    command: Callable[[argparse.Namespace], int] = arguments.run
    return command(arguments)


if __name__ == "__main__":
    raise SystemExit(main())
