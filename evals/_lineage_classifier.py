import argparse
import json
import math
import sys
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Annotated, Literal, Protocol, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
)

from evals._decision_lineage import (
    FIXTURE,
    RELATIONSHIPS,
    SPLIT_FIXTURE,
    LineageDataset,
    LineageSplit,
    Partition,
    Prediction,
    PredictionSet,
    ResolvedPair,
    dataset_register,
    evaluation_report,
    load_dataset,
    load_split,
    partition_claims,
    partition_pairs,
    resolve_pairs,
    similarity_index,
)
from fakeyou.debrief.lineage import comparison_window
from fakeyou.debrief.lineage_classifier import (
    MAX_CANDIDATES,
    PROMPT_VERSION,
    VALIDATOR_VERSION,
    ClassifierRequest,
    PreparedCall,
    PromptVersion,
    ValidatorVersion,
    claim_view,
    prepare_call,
    validate_output,
)
from fakeyou.debrief.lineage_retrieval import (
    Retrieval,
    retrieval_text,
)

PILOT_FIXTURE = Path(__file__).parent / "fixtures" / "decision-lineage-pilot.json"


_STRICT = ConfigDict(extra="forbid", frozen=True)
_Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]


class Provenance(BaseModel):
    model_config = _STRICT

    provider: str
    model: str
    service_tier: str
    thinking_level: str
    max_output_tokens: int
    timeout_seconds: float
    langchain_google_genai: str
    google_genai: str
    head: str
    plan_sha256: str
    dataset_sha256: str
    split_sha256: str
    approval_id: str
    recorded_at: str


class CassetteEntry(BaseModel):
    model_config = _STRICT

    outcome: Literal["response"] = "response"
    request_digest: _Digest
    model: str
    prompt_version: PromptVersion
    response: str
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    thinking_tokens: Annotated[int, Field(ge=0)] = 0
    call: int | None = None
    attempt: int | None = None
    provenance: Provenance | None = None


class CassetteFailure(BaseModel):
    model_config = _STRICT

    outcome: Literal["error", "usage_unknown"]
    request_digest: _Digest
    model: str
    prompt_version: PromptVersion
    call: int
    attempt: int
    error_kind: str | None
    error_status: int | None
    provenance: Provenance


_CASSETTE_LINE: TypeAdapter[CassetteEntry | CassetteFailure] = TypeAdapter(
    Annotated[CassetteEntry | CassetteFailure, Field(discriminator="outcome")]
)


class CassetteMissError(LookupError):
    pass


class Provider(Protocol):
    def respond(self, request: ClassifierRequest, model: str) -> CassetteEntry: ...


@dataclass(frozen=True, slots=True)
class ReplayProvider:
    entries: Mapping[tuple[str, str], CassetteEntry]

    @classmethod
    def load(cls, path: Path) -> "ReplayProvider":
        entries: dict[tuple[str, str], CassetteEntry] = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                entry = _CASSETTE_LINE.validate_json(line)
                if isinstance(entry, CassetteEntry):
                    entries[(entry.request_digest, entry.model)] = entry
        return cls(entries)

    def respond(self, request: ClassifierRequest, model: str) -> CassetteEntry:
        entry = self.entries.get((request.digest(model), model))
        if entry is None:
            raise CassetteMissError(
                f"no recorded response for request {request.digest(model)[:12]}"
            )
        return entry


class Pricing(BaseModel):
    model_config = _STRICT

    input_per_million_usd: float
    output_per_million_usd: float
    source: str
    retrieved: date
    valid_until: date


class RunCaps(BaseModel):
    model_config = _STRICT

    max_calls: Annotated[int, Field(ge=1)]
    max_input_tokens: Annotated[int, Field(ge=1)]
    max_output_tokens: Annotated[int, Field(ge=1)]
    max_output_tokens_per_call: Annotated[int, Field(ge=1)]
    max_spend_usd: Annotated[float, Field(gt=0)]


def spend(pricing: Pricing, input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens * pricing.input_per_million_usd
        + output_tokens * pricing.output_per_million_usd
    ) / 1_000_000


StopReason = Literal[
    "completed",
    "call_cap",
    "input_token_cap",
    "output_token_cap",
    "spend_cap",
    "input_bound_exceeded",
    "invalid_output_rate",
    "provider_errors",
    "provider_rejected",
    "usage_unknown",
    "usage_over_bound",
    "model_mismatch",
    "secret_in_record",
]


class RunStoppedError(Exception):
    def __init__(self, reason: StopReason) -> None:
        super().__init__(reason)
        self.reason: StopReason = reason


class CallFailedError(Exception):
    pass


class StopRules(BaseModel):
    model_config = _STRICT

    consecutive_provider_errors: Annotated[int, Field(ge=1)] = 3
    invalid_output_after_calls: Annotated[int, Field(ge=1)] = 5
    max_invalid_output_rate: Annotated[float, Field(ge=0, le=1)] = 0.2
    validator: ValidatorVersion = VALIDATOR_VERSION


@dataclass
class PipelineResult:
    predictions: dict[str, Prediction] = field(default_factory=dict)
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    spend_usd: float = 0.0
    failed_calls: int = 0
    invalid_calls: int = 0
    reasons: Counter[str] = field(default_factory=Counter)
    stop: StopReason = "completed"


def _pair_index(pairs: Sequence[ResolvedPair]) -> dict[tuple[str, str], ResolvedPair]:
    return {
        (resolved.first.record.record_id, resolved.second.record.record_id): resolved
        for resolved in pairs
        if resolved.first.record is not None and resolved.second.record is not None
    }


def _require_inside(pairs: Sequence[ResolvedPair], claims: Collection[str]) -> None:
    outside = sorted(
        resolved.pair.id
        for resolved in pairs
        if not {resolved.pair.first, resolved.pair.second} <= set(claims)
    )
    if outside:
        raise ValueError(f"pairs reach outside the candidate pool: {outside}")


def planned_calls(
    dataset: LineageDataset,
    pairs: Sequence[ResolvedPair],
    claims: Collection[str],
    prompt_version: PromptVersion = PROMPT_VERSION,
    retrieval: Retrieval = "lexical",
) -> tuple[PreparedCall, ...]:
    _require_inside(pairs, claims)
    register = dataset_register(dataset, claims)
    index = similarity_index([retrieval_text(record) for record in register.records], retrieval)
    later = {
        resolved.second.record.record_id: resolved.second.record
        for resolved in pairs
        if resolved.second.record
    }
    calls = (
        prepare_call(later[record_id], register, index, prompt_version=prompt_version)
        for record_id in sorted(later)
    )
    return tuple(call for call in calls if call is not None)


def forced_calls(
    dataset: LineageDataset,
    pairs: Sequence[ResolvedPair],
    claims: Collection[str],
    prompt_version: PromptVersion = PROMPT_VERSION,
    retrieval: Retrieval = "lexical",
) -> tuple[PreparedCall, ...]:
    _require_inside(pairs, claims)
    register = dataset_register(dataset, claims)
    index = similarity_index([retrieval_text(record) for record in register.records], retrieval)
    by_id = {record.record_id: record for record in register.records}
    forced: dict[str, set[str]] = {}
    for resolved in pairs:
        if resolved.first.record is not None and resolved.second.record is not None:
            forced.setdefault(resolved.second.record.record_id, set()).add(
                resolved.first.record.record_id
            )
    calls = []
    for later_id in sorted(forced):
        later = by_id[later_id]
        ranked = sorted(
            comparison_window(later.scope, register) - forced[later_id],
            key=lambda i: (-index.similarity(retrieval_text(later), retrieval_text(by_id[i])), i),
        )
        chosen = sorted(forced[later_id] | set(ranked[: MAX_CANDIDATES - len(forced[later_id])]))
        candidates = tuple(by_id[i] for i in chosen)
        request = ClassifierRequest(
            prompt_version=prompt_version,
            later=claim_view("later", later),
            candidates=tuple(
                claim_view(f"c{position}", record) for position, record in enumerate(candidates, 1)
            ),
        )
        calls.append(PreparedCall(later, candidates, request))
    return tuple(calls)


def partition_scope(
    dataset: LineageDataset, partition: Partition
) -> tuple[tuple[ResolvedPair, ...], tuple[PreparedCall, ...]]:
    split = load_split()
    pairs = partition_pairs(split, resolve_pairs(dataset))[partition]
    return pairs, planned_calls(dataset, pairs, partition_claims(split, partition))


def _stop_before(
    result: PipelineResult, caps: RunCaps, pricing: Pricing, estimate: int
) -> StopReason | None:
    if result.calls >= caps.max_calls:
        return "call_cap"
    if result.input_tokens + estimate > caps.max_input_tokens:
        return "input_token_cap"
    if result.output_tokens + caps.max_output_tokens_per_call > caps.max_output_tokens:
        return "output_token_cap"
    worst = spend(pricing, estimate, caps.max_output_tokens_per_call)
    if result.spend_usd + worst > caps.max_spend_usd:
        return "spend_cap"
    return None


OFFLINE_ESTIMATE = (
    "offline estimate: input tokens are characters / 3 and output is the per-call cap; "
    "neither is a provider token count, so these caps are not a monetary guarantee for a live run"
)


def estimate_input_tokens(request: ClassifierRequest) -> int:
    characters = len(request.system_prompt) + len(request.model_dump_json())
    return math.ceil(characters / 3)


def _invalid_rate_exceeded(result: PipelineResult, rules: StopRules) -> bool:
    return (
        result.calls >= rules.invalid_output_after_calls
        and result.invalid_calls / result.calls > rules.max_invalid_output_rate
    )


def run_pipeline(
    calls: Sequence[PreparedCall],
    pairs: Sequence[ResolvedPair],
    provider: Provider,
    run: tuple[str, Pricing, RunCaps],
    rules: StopRules | None = None,
) -> PipelineResult:
    model, pricing, caps = run
    rules = rules or StopRules()
    index = _pair_index(pairs)
    result = PipelineResult()
    for call in calls:
        stop = _stop_before(result, caps, pricing, estimate_input_tokens(call.request))
        if stop is None and _invalid_rate_exceeded(result, rules):
            stop = "invalid_output_rate"
        if stop is not None:
            result.stop = stop
            break
        try:
            entry = provider.respond(call.request, model)
        except RunStoppedError as stopped:
            result.stop = stopped.reason
            break
        except CallFailedError:
            result.failed_calls += 1
            result.reasons["provider_error"] += len(call.candidates)
            continue
        result.calls += 1
        result.input_tokens += entry.input_tokens
        result.output_tokens += entry.output_tokens
        result.spend_usd = spend(pricing, result.input_tokens, result.output_tokens)
        decisions = validate_output(call, entry.response, rules.validator)
        result.invalid_calls += all(
            decision.reason == "invalid_output" for decision in decisions.values()
        )
        for ref, decision in decisions.items():
            result.reasons[decision.reason or decision.label] += 1
            resolved = index.get((call.record_for(ref).record_id, call.later.record_id))
            if resolved is not None:
                result.predictions[resolved.pair.id] = Prediction(
                    pair_id=resolved.pair.id, label=decision.label, evidence=decision.evidence
                )
    return result


RETRIEVAL_RECALL_GATE = 0.95


def unpresented(pairs: Sequence[ResolvedPair], calls: Sequence[PreparedCall]) -> frozenset[str]:
    compared = {
        (record.record_id, call.later.record_id) for call in calls for record in call.candidates
    }
    return frozenset(
        resolved.pair.id
        for resolved in pairs
        if resolved.first.record is not None
        and resolved.second.record is not None
        and resolved.pair.temporal_order == "strictly_earlier"
        and (resolved.first.record.record_id, resolved.second.record.record_id) not in compared
    )


@dataclass(frozen=True, slots=True)
class RetrievalGate:
    relationship_recall: float | None
    unpresented_pairs: tuple[str, ...]

    @property
    def failures(self) -> tuple[str, ...]:
        recall = self.relationship_recall
        if recall is None or recall >= RETRIEVAL_RECALL_GATE:
            return ()
        return (f"relationship retrieval recall {recall} < {RETRIEVAL_RECALL_GATE}",)


def retrieval_gate(pairs: Sequence[ResolvedPair], missed: frozenset[str]) -> RetrievalGate:
    eligible = [
        resolved
        for resolved in pairs
        if resolved.pair.label in RELATIONSHIPS
        and resolved.first.record is not None
        and resolved.second.record is not None
        and resolved.pair.temporal_order == "strictly_earlier"
    ]
    found = sum(resolved.pair.id not in missed for resolved in eligible)
    return RetrievalGate(
        relationship_recall=found / len(eligible) if eligible else None,
        unpresented_pairs=tuple(sorted(missed)),
    )


def end_to_end(
    pairs: Sequence[ResolvedPair], calls: Sequence[PreparedCall], result: PipelineResult
) -> dict[str, object]:
    compared = {
        (record.record_id, call.later.record_id) for call in calls for record in call.candidates
    }
    positives = [resolved for resolved in pairs if resolved.pair.label in RELATIONSHIPS]
    outcome: Counter[str] = Counter()
    for resolved in positives:
        first, second = resolved.first.record, resolved.second.record
        prediction = result.predictions.get(resolved.pair.id)
        if first is None or second is None:
            outcome["excluded_broken_evidence"] += 1
        elif resolved.pair.temporal_order != "strictly_earlier":
            outcome["excluded_no_time_order"] += 1
        elif (first.record_id, second.record_id) not in compared:
            outcome["missed_by_retrieval"] += 1
        elif prediction is None:
            outcome["not_called"] += 1
        elif prediction.label == resolved.pair.label:
            outcome["correct"] += 1
        else:
            outcome["wrong_or_abstained"] += 1
    return {
        "relationship_pairs": len(positives),
        "outcomes": dict(sorted(outcome.items())),
        "end_to_end_recall": outcome["correct"] / len(positives) if positives else None,
    }


class LiveSettings(BaseModel):
    model_config = _STRICT

    service_tier: Literal["standard"]
    timeout_seconds: Annotated[float, Field(gt=0, le=120)]
    max_attempts_per_call: Literal[1, 2]
    max_input_tokens_per_call: Annotated[int, Field(ge=1)]
    message_overhead_tokens: Annotated[int, Field(ge=0)]


class PilotPlan(BaseModel):
    model_config = _STRICT

    provider: Literal["google"]
    model: Literal["gemini-3.8-flash"]
    reasoning_effort: Literal["low"]
    prompt_version: PromptVersion = "lineage-classifier/v1"
    candidate_selection: Literal["retrieval", "forced"] = "retrieval"
    retrieval: Retrieval = "lexical"
    scoring: Literal["all_pairs", "presented_pairs"] = "all_pairs"
    partition: Partition
    pairs: Annotated[tuple[str, ...], Field(min_length=1)]
    pricing: Pricing
    caps: RunCaps
    live: LiveSettings
    stop_rules: StopRules


def load_plan(path: Path = PILOT_FIXTURE) -> PilotPlan:
    return PilotPlan.model_validate_json(path.read_text(encoding="utf-8"))


def pilot_scope(
    dataset: LineageDataset, plan: PilotPlan, split: LineageSplit | None = None
) -> tuple[tuple[ResolvedPair, ...], tuple[PreparedCall, ...]]:
    split = split or load_split()
    members = partition_pairs(split, resolve_pairs(dataset))[plan.partition]
    chosen = set(plan.pairs)
    pairs = tuple(resolved for resolved in members if resolved.pair.id in chosen)
    missing = chosen - {resolved.pair.id for resolved in pairs}
    if missing:
        raise ValueError(f"pilot pairs outside the {plan.partition} partition: {sorted(missing)}")
    build = forced_calls if plan.candidate_selection == "forced" else planned_calls
    return pairs, build(
        dataset, pairs, partition_claims(split, plan.partition), plan.prompt_version, plan.retrieval
    )


def plan_report(
    dataset: LineageDataset, plan: PilotPlan, split: LineageSplit | None = None
) -> dict[str, object]:
    split = split or load_split()
    pairs, calls = pilot_scope(dataset, plan, split)
    inputs = [estimate_input_tokens(call.request) for call in calls]
    worst_input = sum(inputs)
    worst_output = len(calls) * plan.caps.max_output_tokens_per_call
    return {
        "model": plan.model,
        "provider": plan.provider,
        "partition": plan.partition,
        "pilot_pairs": len(pairs),
        "pilot_labels": dict(sorted(Counter(resolved.pair.label for resolved in pairs).items())),
        "pilot_languages": dict(
            sorted(Counter(resolved.pair.language for resolved in pairs).items())
        ),
        "candidate_pool": {
            "partition": plan.partition,
            "claims": len(partition_claims(split, plan.partition)),
        },
        "calls": len(calls),
        "candidates_compared": sum(len(call.candidates) for call in calls),
        "budget_basis": OFFLINE_ESTIMATE,
        "estimated_input_tokens": {"total": worst_input, "max_per_call": max(inputs, default=0)},
        "worst_case_output_tokens": worst_output,
        "worst_case_spend_usd": round(spend(plan.pricing, worst_input, worst_output), 4),
        "caps": plan.caps.model_dump(),
        "pricing": plan.pricing.model_dump(mode="json"),
        "within_caps_by_offline_estimate": len(calls) <= plan.caps.max_calls
        and worst_input <= plan.caps.max_input_tokens
        and worst_output <= plan.caps.max_output_tokens
        and spend(plan.pricing, worst_input, worst_output) <= plan.caps.max_spend_usd,
    }


def replay_report(
    dataset: LineageDataset,
    plan: PilotPlan,
    provider: Provider,
    version: ValidatorVersion | None = None,
    split: LineageSplit | None = None,
) -> dict[str, object]:
    pairs, calls = pilot_scope(dataset, plan, split)
    rules = (
        plan.stop_rules
        if version is None
        else plan.stop_rules.model_copy(update={"validator": version})
    )
    result = run_pipeline(calls, pairs, provider, (plan.model, plan.pricing, plan.caps), rules)
    predictions = PredictionSet(
        predictor=f"{plan.model}:{plan.prompt_version}",
        predictions=tuple(result.predictions.values()),
    )
    evaluated = len(result.predictions)
    report = evaluation_report(predictions, pairs, dataset.benchmark_status)
    if plan.scoring == "presented_pairs":
        missed = unpresented(pairs, calls)
        gate = retrieval_gate(pairs, missed)
        scored = tuple(resolved for resolved in pairs if resolved.pair.id not in missed)
        report = evaluation_report(predictions, scored, dataset.benchmark_status)
        report["gate_failures"] = [*cast(list[str], report["gate_failures"]), *gate.failures]
        report["scoring"] = {
            "rule": plan.scoring,
            "relationship_retrieval_recall": gate.relationship_recall,
            "unpresented_pairs": list(gate.unpresented_pairs),
        }
    return {
        **report,
        "pipeline": {
            "budget_basis": "recorded cassette usage; pre-call cap checks use the "
            + OFFLINE_ESTIMATE,
            "calls": result.calls,
            "failed_calls": result.failed_calls,
            "invalid_output_calls": result.invalid_calls,
            "stop": result.stop,
            "input_tokens": result.input_tokens,
            "output_tokens": result.output_tokens,
            "spend_usd": round(result.spend_usd, 6),
            "spend_per_evaluated_pair_usd": round(result.spend_usd / evaluated, 6)
            if evaluated
            else None,
            "decisions": dict(sorted(result.reasons.items())),
        },
        "end_to_end": end_to_end(pairs, calls, result),
    }


def _write(report: Mapping[str, object]) -> None:
    sys.stdout.write(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals._lineage_classifier",
        description="Offline lineage classifier pilot: plan and cassette replay, no provider calls",
    )
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    parser.add_argument("--split", type=Path, default=SPLIT_FIXTURE)
    parser.add_argument("--plan", type=Path, default=PILOT_FIXTURE)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("plan", help="Calls, token estimates and worst-case spend of the pilot")
    replay = commands.add_parser("replay", help="Score recorded responses from a cassette")
    replay.add_argument("--cassette", type=Path, required=True)
    arguments = parser.parse_args(argv)
    dataset = load_dataset(arguments.dataset)
    plan = load_plan(arguments.plan)
    split = load_split(arguments.split)
    commands_run: dict[str, Callable[[], Mapping[str, object]]] = {
        "plan": lambda: plan_report(dataset, plan, split),
        "replay": lambda: replay_report(
            dataset, plan, ReplayProvider.load(arguments.cassette), split=split
        ),
    }
    _write(commands_run[arguments.command]())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
