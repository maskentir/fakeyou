import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fakeyou.audio.playback import PlaybackEngine, PlaybackEvent
from fakeyou.audio.voice_activity import SlotBinder
from fakeyou.config.settings import Settings
from fakeyou.conversation.meeting_turns import MeetingTurns
from fakeyou.conversation.session import MeetingAudio, SessionConfig
from fakeyou.foundation.clock import using_clock
from fakeyou.foundation.participation import ParticipationLevel
from fakeyou.foundation.transcript import (
    AttentionContext,
    TranscriptEvent,
    TranscriptUpdate,
)
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.observability.journal import Journal
from fakeyou.orchestration.assembly import (
    AgentWiring,
    ModelWiring,
    TurnBehavior,
    open_conversation,
)
from fakeyou.orchestration.kernel_port import KernelPort
from fakeyou.orchestration.spoken_log import SpokenLog
from fakeyou.orchestration.transcript import (
    DrainOptions,
    TranscriptDrain,
    TranscriptSinks,
    build_transcript_callback,
)
from fakeyou.orchestration.turn_feed import EarlyCommit, TurnFeed
from fakeyou.perception.percepts import NOISE_CONTENT
from fakeyou.persistence.record import ChatEntry, MeetingRecord, ScreenEntry, TranscriptEntry
from fakeyou.replay.compare import Comparison, compare_journals
from fakeyou.replay.fixture import ReplayFixture, RosterPerson
from fakeyou.replay.pacer import PacedWriter
from fakeyou.replay.recorded import RecordedJudge, RecordedModel, RecordedSynthesizer
from fakeyou.session.contracts import ChatObserved, Endpoint, RosterObserved, ScreenObserved
from fakeyou.session.kernel import SessionKernel
from fakeyou.speech.contract import PreparedSpeech, ReceiptObserver

LANES = {
    "vad": "audio",
    "interim": "speech",
    "final": "speech",
    "chat": "meeting",
    "screen": "meeting",
    "attention": "meeting",
    "roster": "speech",
}


@dataclass(frozen=True, slots=True)
class ReplayInput:
    offset: float
    kind: str
    text: str = ""
    entry: TranscriptEntry | ChatEntry | ScreenEntry | None = None
    active: bool = False
    people: tuple[RosterPerson, ...] = ()
    synced: bool = False


REPLAY_OWNER_ID = "replay_owner"
REPLAY_TWIN_ID = "replay_twin"


@dataclass(frozen=True, slots=True)
class RecordedBehavior:
    owner_id: str = REPLAY_OWNER_ID
    twin_id: str = REPLAY_TWIN_ID
    twin_names: tuple[str, ...] = ()
    wake_phrases: tuple[str, ...] = ()
    barge_in: bool = False
    participant_policy_enabled: bool = False
    participation_level: ParticipationLevel | None = None


@dataclass(frozen=True, slots=True)
class ReplayResult:
    rows: tuple[dict[str, Any], ...]
    comparison: Comparison


class EngineAudio:
    def __init__(self, engine: PlaybackEngine) -> None:
        self._engine = engine
        self._cues: asyncio.Task[None] | None = None

    def prepare_cues(self, texts: Sequence[str]) -> None:
        if self._cues is None:
            self._cues = asyncio.create_task(self._prepare_cues(tuple(texts)))

    async def _prepare_cues(self, texts: tuple[str, ...]) -> None:
        for text in texts:
            await self._engine.prepare_cue(text)

    async def play_cue(self, text: str, *, transcript_id: str | None = None) -> bool:
        return await self._engine.play_cue(text, transcript_id=transcript_id)

    async def speak(
        self,
        text: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> None:
        await self._engine.speak(
            text, sentence_index=sentence_index, transcript_id=transcript_id, language=language
        )

    async def prepare(
        self,
        text: str,
        *,
        sentence_index: int | None = None,
        transcript_id: str | None = None,
        language: str | None = None,
    ) -> PreparedSpeech | None:
        return await self._engine.prepare(
            text, sentence_index=sentence_index, transcript_id=transcript_id, language=language
        )

    async def speak_prepared(self, prepared: PreparedSpeech) -> None:
        await self._engine.speak_prepared(prepared)

    async def stop_playback(self) -> None:
        await self._engine.stop()

    def observe_receipts(self, observer: ReceiptObserver) -> None:
        self._engine.observe_receipts(observer)

    @property
    def is_speaking(self) -> bool:
        return self._engine.is_speaking

    async def stop(self) -> None:
        if self._cues is not None:
            self._cues.cancel()
        await self._engine.close()

    def raise_if_failed(self) -> None:
        return None

    async def wait_failed(self) -> None:
        return None


def recorded_behavior(session_path: Path) -> RecordedBehavior:
    session = json.loads(session_path.read_text(encoding="utf-8"))
    persona = session.get("persona") or {}
    names = tuple(
        dict.fromkeys(
            name
            for name in (session.get("twin_name"), persona.get("display_name"))
            if isinstance(name, str) and name
        )
    )
    phrases = str(session.get("wake_phrase") or "")
    raw_level = session.get("participation_level")
    level: ParticipationLevel | None = (
        raw_level if raw_level in ("observer", "addressed", "contributor", "owner-voice") else None
    )
    return RecordedBehavior(
        owner_id=str(session.get("owner_id") or REPLAY_OWNER_ID),
        twin_id=str(session.get("twin_id") or REPLAY_TWIN_ID),
        twin_names=names,
        wake_phrases=tuple(phrase.strip() for phrase in phrases.split(",") if phrase.strip()),
        barge_in=bool(session.get("barge_in")),
        participant_policy_enabled=bool(session.get("participant_policy_enabled")),
        participation_level=level,
    )


def schedule(fixture: ReplayFixture, *, attention: bool = False) -> tuple[ReplayInput, ...]:
    items: list[ReplayInput] = [
        ReplayInput(edge.offset, "vad", active=edge.active) for edge in fixture.edges
    ]
    items.extend(
        ReplayInput(roster.offset, "roster", people=roster.people, synced=roster.synced)
        for roster in fixture.rosters
    )
    for final in fixture.finals:
        items.extend(
            _interims(
                final.offset, final.entry.text, final.interims, final.first_interim_to_final_ms
            )
        )
        items.append(ReplayInput(final.offset, "final", text=final.entry.text, entry=final.entry))
    for percept in fixture.percepts:
        if isinstance(percept.entry, ChatEntry):
            if percept.entry.own or percept.entry.backlog:
                continue
            items.append(ReplayInput(percept.offset, "chat", entry=percept.entry))
            continue
        items.append(ReplayInput(percept.offset, "screen", entry=percept.entry))
        if attention:
            items.append(ReplayInput(percept.offset, "attention", entry=percept.entry))
    return tuple(sorted(items, key=lambda item: item.offset))


def _interims(
    final_offset: float, text: str, count: int, first_interim_to_final_ms: float | None
) -> list[ReplayInput]:
    if count <= 0:
        return []
    window = (first_interim_to_final_ms or 0.0) / 1000
    words = text.split()
    items: list[ReplayInput] = []
    for index in range(1, count + 1):
        offset = final_offset - window * (count - index + 1) / count
        size = max(1, round(len(words) * index / (count + 1))) if words else index
        prefix = " ".join(words[:size]) if words else text[:size]
        items.append(ReplayInput(offset, "interim", text=prefix))
    return items


@dataclass(frozen=True, slots=True)
class ReplayOptions:
    record_path: Path
    behavior: RecordedBehavior = field(default_factory=RecordedBehavior)
    reply_latency_scale: float = 1.0
    speculative_replies: bool = False


async def replay_session(
    fixture: ReplayFixture,
    settings: Settings,
    config: SessionConfig,
    options: ReplayOptions,
) -> ReplayResult:
    loop = asyncio.get_running_loop()
    conversation = settings.conversation.model_copy(
        update={"speculative_replies": options.speculative_replies}
    )
    replayed = settings.model_copy(update={"conversation": conversation})
    with using_clock(loop.time):
        return await _replay(fixture, replayed, config, options)


async def _replay(
    fixture: ReplayFixture,
    settings: Settings,
    config: SessionConfig,
    options: ReplayOptions,
) -> ReplayResult:
    loop = asyncio.get_running_loop()
    rows: list[dict[str, Any]] = []
    started = fixture.started_at

    def wall_clock() -> datetime:
        return started + timedelta(seconds=loop.time())

    journal = Journal(
        fixture.meeting_id,
        emit=lambda line: rows.append(json.loads(line)),
        now=wall_clock,
        echo=False,
    )
    record = MeetingRecord(options.record_path, journal=journal, now=wall_clock)
    kernel = KernelPort(
        SessionKernel(session_id=fixture.meeting_id, attempt_id=f"replay-{fixture.meeting_id}"),
        clock=wall_clock,
        journal=journal,
    )
    behavior = options.behavior
    engine = PlaybackEngine(
        RecordedSynthesizer(fixture.syntheses, faults=fixture.synthesis_faults, journal=journal),
        PacedWriter(),
        on_event=_playback_journal(journal, record, kernel),
        diagnostics=Diagnostics(journal=journal),
    )
    audio: MeetingAudio = EngineAudio(engine)
    wiring = ModelWiring(
        reply=lambda: RecordedModel(
            fixture.replies, fixture.plans, latency_scale=options.reply_latency_scale
        ),
        judge=lambda _names: RecordedJudge(fixture.verdicts, fixture.finals, origin=loop.time()),
    )
    try:
        async with (
            kernel.running(),
            open_conversation(
                settings,
                config,
                agent=AgentWiring(history=record, verify_gate=False, apologize=False),
                behavior=TurnBehavior(
                    on_transition=lambda *_args: None,
                    wake_phrases=behavior.wake_phrases,
                    twin_names=behavior.twin_names,
                    barge_in=behavior.barge_in,
                    kernel=kernel,
                    presence=kernel.presence,
                ),
                diagnostics=Diagnostics(journal=journal),
                models=wiring,
            ) as turns,
        ):
            kernel.call_state("in_call")
            turns.bind(audio)
            turns.resume()
            drain = build_transcript_callback(
                sinks=TranscriptSinks(journal=journal, record=record, kernel=kernel),
                binder=SlotBinder(),
                voice_activity=None,
                options=DrainOptions(per_stream_enabled=config.conversation.per_stream_enabled),
            )
            judge = settings.turn_judge
            feed = TurnFeed(
                turns.actor,
                journal=journal,
                early=(
                    EarlyCommit(judge.commit_hold_seconds, drain.early_event)
                    if judge.early_commit_enabled and not config.conversation.per_stream_enabled
                    else None
                ),
            )
            feed.attach(kernel)
            try:
                inputs = schedule(fixture, attention=config.attention.enabled)
                await _feed(inputs, _Sinks(drain, turns, journal, kernel))
                await kernel.settled()
                await turns.actor.wait_idle()
            finally:
                await feed.close()
    finally:
        await audio.stop()
        record.close()
    return ReplayResult(tuple(rows), compare_journals(list(fixture.rows), rows))


def _playback_journal(
    journal: Journal, record: MeetingRecord, kernel: KernelPort
) -> Callable[[PlaybackEvent], None]:
    spoken = SpokenLog(journal, record)

    def observe(event: PlaybackEvent) -> None:
        kernel.playback(event)
        spoken.observe(event)

    return observe


@dataclass(frozen=True, slots=True)
class _Sinks:
    drain: TranscriptDrain
    turns: MeetingTurns
    journal: Journal
    kernel: KernelPort


async def _feed(inputs: tuple[ReplayInput, ...], sinks: _Sinks) -> None:
    origin = asyncio.get_running_loop().time()
    lanes = {
        lane: [item for item in inputs if LANES[item.kind] == lane] for lane in set(LANES.values())
    }
    async with asyncio.TaskGroup() as group:
        for items in lanes.values():
            group.create_task(_play_lane(items, origin, sinks))


async def _play_lane(items: list[ReplayInput], origin: float, sinks: _Sinks) -> None:
    loop = asyncio.get_running_loop()
    for item in items:
        delay = origin + item.offset - loop.time()
        if delay > 0:
            await asyncio.sleep(delay)
        await _deliver(item, sinks)


async def _deliver(item: ReplayInput, sinks: _Sinks) -> None:
    entry = item.entry
    match item.kind:
        case "vad":
            sinks.journal.record(
                "speech_started" if item.active else "speech_stopped", source="audio"
            )
            await sinks.drain.on_vad(active=item.active)
        case "interim":
            await sinks.drain.on_interim(TranscriptUpdate(text=item.text, final=False))
        case "final" if isinstance(entry, TranscriptEntry):
            await sinks.drain(
                TranscriptUpdate(
                    text=entry.text,
                    final=True,
                    timestamp=entry.spoken_at,
                    stream_id=entry.stream_id,
                )
            )
        case "chat" if isinstance(entry, ChatEntry):
            sinks.kernel.chat(
                ChatObserved(
                    message_id=entry.ref,
                    device_id=entry.sender_id,
                    text=entry.text,
                    own=entry.own,
                    backlog=entry.backlog,
                ),
                heard=None if entry.own or entry.backlog else _chat_event(entry),
            )
        case "screen" if isinstance(entry, ScreenEntry):
            sinks.kernel.observe(
                "vision",
                ScreenObserved(
                    title=entry.title,
                    reading_ref=entry.ref,
                    meeting_content=entry.content not in NOISE_CONTENT,
                ),
            )
        case "attention" if isinstance(entry, ScreenEntry):
            sinks.turns.receive_attention(_attention_event(entry), channel="voice")
        case "roster":
            sinks.kernel.observe(
                "meet_protocol",
                RosterObserved(
                    endpoints=tuple(
                        Endpoint(
                            device_id=person.device_id,
                            display_name=person.name,
                            present=person.present,
                            parent_device_id=person.parent,
                            current_user=person.own,
                        )
                        for person in item.people
                    ),
                    synced=item.synced,
                ),
            )
        case _:
            pass


def _chat_event(entry: ChatEntry) -> TranscriptEvent:
    return TranscriptEvent(
        id=entry.ref,
        timestamp=entry.sent_at.isoformat(),
        source="meeting_chat",
        text=entry.text,
        finalized=True,
        participant_id=entry.sender_id,
        speaker_evidence_id=None,
        display_claim=entry.sender or None,
    )


def _attention_event(entry: ScreenEntry) -> TranscriptEvent:
    points = "; ".join(entry.key_points[:2])
    seen = f"{entry.title}: {points}" if points else entry.title
    context = AttentionContext(
        kind="screen",
        trigger_text=f"The shared screen is now {seen}.",
        trigger_event_id=entry.ref,
    )
    return TranscriptEvent(
        id=f"attention-{entry.ref}",
        timestamp=entry.shown_at.isoformat(),
        source="meeting_attention",
        text=context.trigger_text,
        finalized=True,
        participant_id="unknown",
        speaker_evidence_id=None,
        attention=context,
    )
