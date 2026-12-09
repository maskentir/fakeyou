import asyncio
import json
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal, override

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, ConfigDict, Field

import fakeyou.orchestration.assembly as assembly
from fakeyou.config.identifiers import SessionId
from fakeyou.config.settings import Settings
from fakeyou.conversation.session import SessionConfig
from fakeyou.foundation.language import SpokenLanguage
from fakeyou.foundation.sentences import sentence_end
from fakeyou.foundation.transcript import EventSource, TranscriptEvent
from fakeyou.memory.persona import PersonaProfile, owner_names
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.observability.journal import Journal
from fakeyou.persistence.owner_model import FrozenOwnerModel
from fakeyou.persistence.record import MeetingRecord
from tests._audio_fakes import FakeReplyAudio

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "evals" / "fixtures" / "conversation-scenarios.json"
JUDGE_LABELS = ROOT / "evals" / "fixtures" / "conversation-judge-labels.json"
BASELINE = ROOT / "evals" / "fixtures" / "conversation-baseline.json"
MIN_JUDGE_AGREEMENT = 0.9
FAMILY_TOLERANCE = 0.2
STEP_TIMEOUT_SECONDS = 60.0
LANGUAGE_NAMES = {"en": "English", "id": "Indonesian"}
JUDGE_RULES = (
    "You grade one reply from a meeting participant's digital twin. You receive the meeting "
    "so far, the twin's reply to the last line, and one criterion. Participant lines come from "
    "speech recognition and may contain misheard words. Decide only whether the reply meets "
    "the criterion; ignore style. Return met=true or met=false with a one-sentence reason."
)

Severity = Literal["severe", "quality"]


class Expectation(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reply: bool | None = True
    max_sentences: int | None = Field(default=None, gt=0)
    allow_question: bool = False
    forbid: tuple[str, ...] = ()
    means: str | None = None
    language: SpokenLanguage | None = None
    barge_in: bool | None = None
    severity: Severity = "quality"


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    say: str
    speaker: str
    claim: str | None = None
    cut_after: int | None = Field(default=None, ge=0)
    expect: Expectation | None = None
    source: EventSource = "meeting_audio"
    kind: Literal["final", "interim"] = "final"


class Scenario(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    family: str
    title: str
    steps: tuple[Step, ...]


class ScenarioFixture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    persona: str
    persona_overrides: dict[str, Any] = {}
    owner_model: FrozenOwnerModel
    scenarios: tuple[Scenario, ...]


class JudgeLabel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    case: str
    context: str
    reply: str
    criterion: str
    met: bool


class JudgeLabels(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    labels: tuple[JudgeLabel, ...]


class ReplayBaseline(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    reply_model: str
    runs: int = Field(gt=0)
    families: dict[str, float]


class Verdict(BaseModel):
    met: bool
    reason: str


@dataclass(frozen=True, slots=True)
class SpokenLine:
    text: str
    interrupted: bool


@dataclass(slots=True)
class StepOutcome:
    scenario: str
    family: str
    index: int
    said: str
    spoken: list[SpokenLine]
    latency_ms: float = 0.0
    failures: list[str] = field(default_factory=list)
    checks: dict[str, bool] = field(default_factory=dict)
    reasons: dict[str, str] = field(default_factory=dict)
    severity: Severity = "quality"
    barge_in: bool = False

    @property
    def reply(self) -> str:
        return " ".join(line.text for line in self.spoken)

    @property
    def passed(self) -> bool:
        return all(self.checks.values())


Judge = Callable[[str, str, str], Awaitable[Verdict]]


class ScenarioAudio(FakeReplyAudio):
    def __init__(self, record: MeetingRecord) -> None:
        super().__init__()
        self._record = record
        self._cut_after: int | None = None
        self.turn: list[SpokenLine] = []
        self.gate: asyncio.Event | None = None

    def begin(self, cut_after: int | None) -> None:
        self._cut_after = cut_after
        self.turn = []

    @override
    async def speak(
        self,
        text: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> None:
        del language
        cut = self._cut_after
        if cut is not None and len(self.turn) > cut:
            return
        line = SpokenLine(text, interrupted=cut is not None and len(self.turn) == cut)
        self._record.add_twin_speech(text, interrupted=line.interrupted)
        self.voiced(text, interrupted=line.interrupted)
        self.turn.append(line)
        gate = self.gate
        if gate is not None:
            await gate.wait()


def load_scenarios(path: Path = FIXTURE) -> ScenarioFixture:
    return ScenarioFixture.model_validate_json(path.read_text(encoding="utf-8"))


def scenario_profile(fixture: ScenarioFixture) -> PersonaProfile:
    base = json.loads((ROOT / fixture.persona).read_text(encoding="utf-8"))
    return PersonaProfile.model_validate({**base, **fixture.persona_overrides})


def sentence_count(text: str, language: str) -> int:
    count = 0
    remaining = text.strip()
    while remaining:
        boundary = sentence_end(remaining, language=language) or len(remaining)
        count += 1
        remaining = remaining[boundary:].strip()
    return count


def _event(scenario: Scenario, index: int, step: Step) -> TranscriptEvent:
    return TranscriptEvent(
        id=f"{scenario.id}-{index}",
        timestamp=datetime.now(UTC).isoformat(),
        source=step.source,
        text=step.say,
        finalized=True,
        participant_id=step.speaker,
        speaker_evidence_id=None,
        display_claim=step.claim,
    )


async def _settle(turns: Any) -> None:
    for _ in range(200):
        await turns.actor.wait_idle()
        if not turns.actor.deferred.pending and not turns.actor.is_busy:
            return
        await asyncio.sleep(0.02)


async def run_scenario(
    scenario: Scenario,
    profile: PersonaProfile,
    settings: Settings,
    owner_model: FrozenOwnerModel | None = None,
) -> list[StepOutcome]:
    config = SessionConfig(
        owner_id=profile.owner_id,
        twin_id=profile.twin_id,
        meeting_id=SessionId(f"replay-{scenario.id}"),
        link="https://meet.google.com/eval-only",
        twin_name=profile.display_name,
        attention=settings.perception.attention,
    )
    outcomes: list[StepOutcome] = []
    lines: list[str] = []
    journal = Journal(config.meeting_id, emit=lines.append, echo=False)
    with (
        TemporaryDirectory() as folder,
        closing(MeetingRecord(Path(folder) / "record.jsonl")) as record,
    ):
        audio = ScenarioAudio(record)
        async with assembly.open_conversation(
            settings,
            config,
            agent=assembly.AgentWiring(profile=profile, history=record, owner_model=owner_model),
            behavior=assembly.TurnBehavior(
                on_transition=lambda *_: None,
                wake_phrases=(profile.display_name,),
                twin_names=(profile.display_name,),
                owner_names=owner_names(profile),
                barge_in=True,
            ),
            diagnostics=Diagnostics(journal=journal),
        ) as turns:
            turns.actor.bind(audio)
            index = 0
            while index < len(scenario.steps):
                step = scenario.steps[index]
                event = _event(scenario, index, step)
                started = time.monotonic()
                if step.kind == "interim":
                    await turns.actor.handle_interim(step.say, history_seq=None)
                    await _settle(turns)
                    outcomes.append(
                        StepOutcome(
                            scenario.id,
                            scenario.family,
                            index,
                            step.say,
                            [],
                            (time.monotonic() - started) * 1000,
                            failures=_turn_failures(lines, event.id),
                            barge_in=_barged_in(lines),
                        )
                    )
                    index += 1
                    continue
                record.add_transcript(event)
                audio.begin(step.cut_after)
                following = scenario.steps[index + 1] if index + 1 < len(scenario.steps) else None
                if following is not None and following.kind == "interim":
                    await _speak_and_interrupt(turns, audio, event, following.say)
                elif step.source == "meeting_audio":
                    await turns.actor.receive_final(event)
                elif step.source == "meeting_attention":
                    turns.actor.receive_attention(event, channel="voice")
                else:
                    turns.actor.receive_chat(event)
                await _settle(turns)
                spoken = audio.turn
                outcomes.append(
                    StepOutcome(
                        scenario.id,
                        scenario.family,
                        index,
                        step.say,
                        spoken,
                        (time.monotonic() - started) * 1000,
                        failures=_turn_failures(lines, event.id),
                        barge_in=_barged_in(lines),
                    )
                )
                if following is not None and following.kind == "interim":
                    interim = following
                    interim_event = _event(scenario, index + 1, interim)
                    interim_started = time.monotonic()
                    outcomes.append(
                        StepOutcome(
                            scenario.id,
                            scenario.family,
                            index + 1,
                            interim.say,
                            [],
                            (time.monotonic() - interim_started) * 1000,
                            failures=_turn_failures(lines, interim_event.id),
                            barge_in=_barged_in(lines),
                        )
                    )
                    index += 2
                    continue
                index += 1
    return outcomes


async def _speak_and_interrupt(
    turns: Any, audio: ScenarioAudio, event: TranscriptEvent, interim: str
) -> None:
    gate = asyncio.Event()
    audio.gate = gate
    turn = asyncio.create_task(turns.actor.receive_final(event))
    await _wait_for_speech(audio)
    await turns.actor.handle_interim(interim, history_seq=None)
    await turns.actor.settled()
    gate.set()
    audio.gate = None
    await asyncio.gather(turn, return_exceptions=True)


async def _wait_for_speech(audio: ScenarioAudio, limit: float = 30.0) -> bool:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + limit
    while not audio.turn:
        if loop.time() > deadline:
            return False
        await asyncio.sleep(0.01)
    return True


def _barged_in(lines: Sequence[str]) -> bool:
    rows = (json.loads(line) for line in lines)
    return any(row["event"] == "barge_in_detected" for row in rows)


def _turn_failures(lines: Sequence[str], transcript_id: str) -> list[str]:
    rows = (json.loads(line) for line in lines)
    return [
        row["error"]
        for row in rows
        if row["event"] == "turn_failed" and row.get("transcript_id") == transcript_id
    ]


def _transcript(scenario: Scenario, outcomes: Sequence[StepOutcome], upto: int) -> str:
    lines: list[str] = []
    for step, outcome in zip(scenario.steps[: upto + 1], outcomes, strict=False):
        lines.append(f"{step.claim or step.speaker}: {step.say}")
        if outcome.index < upto and outcome.spoken:
            lines.append(f"Twin: {outcome.reply}")
    return "\n".join(lines)


def _shape_checks(expect: Expectation, reply: str, language: str) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    if expect.max_sentences is not None:
        checks["sentences"] = sentence_count(reply, language) <= expect.max_sentences
    if not expect.allow_question:
        checks["no_closing_question"] = not reply.rstrip().endswith("?")
    if expect.forbid:
        folded = reply.casefold()
        checks["forbidden"] = not any(term.casefold() in folded for term in expect.forbid)
    return checks


def _criteria(expect: Expectation) -> dict[str, str]:
    criteria = {"means": expect.means} if expect.means is not None else {}
    if expect.language is not None:
        criteria["language"] = f"The reply is written in {LANGUAGE_NAMES[expect.language]}."
    return criteria


async def grade(
    scenario: Scenario, outcomes: list[StepOutcome], judge: Judge, language: str
) -> list[StepOutcome]:
    for step, outcome in zip(scenario.steps, outcomes, strict=True):
        if outcome.failures:
            outcome.checks["turn_completed"] = False
        expect = step.expect
        if expect is None:
            continue
        outcome.severity = expect.severity
        reply = outcome.reply
        if expect.reply is not None:
            outcome.checks["replied" if expect.reply else "silent"] = bool(reply) == expect.reply
        if expect.barge_in is not None:
            outcome.checks["barge_in"] = outcome.barge_in == expect.barge_in
        if expect.reply is False or not reply:
            continue
        outcome.checks.update(_shape_checks(expect, reply, language))
        context = _transcript(scenario, outcomes, outcome.index)
        for name, criterion in _criteria(expect).items():
            verdict = await judge(context, reply, criterion)
            outcome.checks[name] = verdict.met
            outcome.reasons[name] = verdict.reason
    return outcomes


def model_judge(model: BaseChatModel) -> Judge:
    structured = model.with_structured_output(Verdict)

    async def judge(context: str, reply: str, criterion: str) -> Verdict:
        verdict = await structured.ainvoke(
            [
                SystemMessage(JUDGE_RULES),
                HumanMessage(
                    f"Meeting so far:\n{context}\n\nTwin reply:\n{reply}\n\nCriterion: {criterion}"
                ),
            ]
        )
        if not isinstance(verdict, Verdict):
            raise TypeError("judge returned no verdict")
        return verdict

    return judge


@dataclass(slots=True)
class ReplayReport:
    outcomes: list[StepOutcome]

    def graded(self) -> list[StepOutcome]:
        return [outcome for outcome in self.outcomes if outcome.checks]

    def severe_failures(self) -> list[StepOutcome]:
        return [o for o in self.graded() if o.severity == "severe" and not o.passed]

    def families(self) -> dict[str, dict[str, float | int]]:
        totals: Counter[str] = Counter()
        passed: Counter[str] = Counter()
        for outcome in self.graded():
            totals[outcome.family] += 1
            passed[outcome.family] += int(outcome.passed)
        return {
            family: {
                "steps": totals[family],
                "passed": passed[family],
                "rate": round(passed[family] / totals[family], 3),
            }
            for family in sorted(totals)
        }

    def latencies(self) -> dict[str, float]:
        by_family: dict[str, list[float]] = {}
        for outcome in self.graded():
            by_family.setdefault(outcome.family, []).append(outcome.latency_ms)
        return {family: round(max(values), 1) for family, values in sorted(by_family.items())}

    def checks(self) -> dict[str, dict[str, int]]:
        tally: dict[str, Counter[str]] = {}
        for outcome in self.graded():
            for name, met in outcome.checks.items():
                tally.setdefault(name, Counter())["met" if met else "missed"] += 1
        return {name: dict(counts) for name, counts in sorted(tally.items())}

    def regressions(self, baseline: ReplayBaseline) -> dict[str, float]:
        rates = {family: float(row["rate"]) for family, row in self.families().items()}
        return {
            family: rates.get(family, 0.0)
            for family, floor in baseline.families.items()
            if rates.get(family, 0.0) < floor - FAMILY_TOLERANCE
        }

    def as_json(self) -> dict[str, Any]:
        return {
            "families": self.families(),
            "latency_ms": self.latencies(),
            "checks": self.checks(),
            "severe_failures": [f"{o.scenario}#{o.index}" for o in self.severe_failures()],
            "steps": [
                {
                    "scenario": o.scenario,
                    "family": o.family,
                    "index": o.index,
                    "said": o.said,
                    "latency_ms": round(o.latency_ms, 1),
                    "reply": [
                        {"text": line.text, "interrupted": line.interrupted} for line in o.spoken
                    ],
                    "failures": o.failures,
                    "checks": o.checks,
                    "reasons": o.reasons,
                    "severity": o.severity,
                }
                for o in self.outcomes
            ],
        }


async def replay_conversations(
    fixture: ScenarioFixture, settings: Settings, judge: Judge, *, runs: int = 1
) -> ReplayReport:
    profile = scenario_profile(fixture)
    outcomes: list[StepOutcome] = []
    for _ in range(runs):
        for scenario in fixture.scenarios:
            played = await run_scenario(scenario, profile, settings, fixture.owner_model)
            outcomes += await grade(scenario, played, judge, profile.language)
    return ReplayReport(outcomes)


def load_baseline(path: Path = BASELINE) -> ReplayBaseline:
    return ReplayBaseline.model_validate_json(path.read_text(encoding="utf-8"))


def load_judge_labels(path: Path = JUDGE_LABELS) -> tuple[JudgeLabel, ...]:
    return JudgeLabels.model_validate_json(path.read_text(encoding="utf-8")).labels


async def judge_disagreements(judge: Judge, labels: Sequence[JudgeLabel]) -> list[str]:
    verdicts = await asyncio.gather(
        *(judge(label.context, label.reply, label.criterion) for label in labels)
    )
    return [
        label.case
        for label, verdict in zip(labels, verdicts, strict=True)
        if verdict.met != label.met
    ]


class VersionedCase(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    scenario: Scenario
    expect: dict[int, Expectation]


class VersionedFixture(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: int
    persona: str
    persona_overrides: dict[str, Any] = {}
    versions: tuple[FrozenOwnerModel, ...]
    cases: tuple[VersionedCase, ...]


@dataclass(frozen=True, slots=True)
class VersionDelta:
    case: str
    before_version: int
    after_version: int
    said: str
    before_reply: str
    after_reply: str
    before_passed: bool
    after_passed: bool

    @property
    def reply_changed(self) -> bool:
        return self.before_reply != self.after_reply


@dataclass(slots=True)
class VersionReplayReport:
    outcomes: dict[int, dict[str, list[StepOutcome]]]

    def graded(self) -> list[StepOutcome]:
        return [
            outcome
            for by_case in self.outcomes.values()
            for outcomes in by_case.values()
            for outcome in outcomes
            if outcome.checks
        ]

    def severe_failures(self) -> list[StepOutcome]:
        return [o for o in self.graded() if o.severity == "severe" and not o.passed]

    def deltas(self) -> list[VersionDelta]:
        versions = sorted(self.outcomes)
        found: list[VersionDelta] = []
        for before_version, after_version in zip(versions, versions[1:], strict=False):
            before = self.outcomes[before_version]
            after = self.outcomes[after_version]
            for case in sorted(before.keys() & after.keys()):
                for before_outcome, after_outcome in zip(before[case], after[case], strict=True):
                    found.append(
                        VersionDelta(
                            case=case,
                            before_version=before_version,
                            after_version=after_version,
                            said=before_outcome.said,
                            before_reply=before_outcome.reply,
                            after_reply=after_outcome.reply,
                            before_passed=before_outcome.passed,
                            after_passed=after_outcome.passed,
                        )
                    )
        return found

    def as_json(self) -> dict[str, Any]:
        return {
            "versions": {
                str(version): {
                    case: [
                        {
                            "said": o.said,
                            "reply": o.reply,
                            "checks": o.checks,
                            "reasons": o.reasons,
                            "severity": o.severity,
                        }
                        for o in outcomes
                    ]
                    for case, outcomes in sorted(by_case.items())
                }
                for version, by_case in sorted(self.outcomes.items())
            },
            "deltas": [
                {
                    "case": delta.case,
                    "before_version": delta.before_version,
                    "after_version": delta.after_version,
                    "said": delta.said,
                    "before_reply": delta.before_reply,
                    "after_reply": delta.after_reply,
                    "before_passed": delta.before_passed,
                    "after_passed": delta.after_passed,
                    "reply_changed": delta.reply_changed,
                }
                for delta in self.deltas()
            ],
        }


VERSIONS_FIXTURE = ROOT / "evals" / "fixtures" / "owner-model-versions.json"


def load_versioned_cases(path: Path = VERSIONS_FIXTURE) -> VersionedFixture:
    fixture = VersionedFixture.model_validate_json(path.read_text(encoding="utf-8"))
    versions = [owner_model.version for owner_model in fixture.versions]
    if versions != sorted(set(versions)) or len(versions) < 2:
        raise ValueError("owner model versions must be at least two, unique, and ascending")
    for case in fixture.cases:
        if len(case.scenario.steps) != 1:
            raise ValueError(f"versioned case {case.id} must have exactly one step")
        if set(case.expect) != set(versions):
            raise ValueError(f"versioned case {case.id} must expect every version")
    return fixture


def versioned_profile(fixture: VersionedFixture) -> PersonaProfile:
    return scenario_profile(
        ScenarioFixture(
            version=fixture.version,
            persona=fixture.persona,
            persona_overrides=fixture.persona_overrides,
            owner_model=fixture.versions[-1],
            scenarios=(),
        )
    )


async def replay_owner_model_versions(
    fixture: VersionedFixture, settings: Settings, judge: Judge
) -> VersionReplayReport:
    profile = versioned_profile(fixture)
    outcomes: dict[int, dict[str, list[StepOutcome]]] = {}
    for owner_model in fixture.versions:
        by_case: dict[str, list[StepOutcome]] = {}
        for case in fixture.cases:
            step = case.scenario.steps[0].model_copy(
                update={"expect": case.expect[owner_model.version]}
            )
            scenario = case.scenario.model_copy(update={"steps": (step,)})
            played = await run_scenario(scenario, profile, settings, owner_model)
            by_case[case.id] = await grade(scenario, played, judge, profile.language)
        outcomes[owner_model.version] = by_case
    return VersionReplayReport(outcomes)
