import asyncio
import shlex
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import AbstractAsyncContextManager, AsyncExitStack, ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

from graphiti_core import Graphiti

from fakeyou.audio.audio import (
    SpeechPipelineSettings,
    StreamCallbacks,
    StreamComponents,
    StreamPolicy,
    open_meeting_audio,
)
from fakeyou.audio.deaf import DeafTiming
from fakeyou.audio.playback import PlaybackEvent
from fakeyou.audio.smart_turn import SmartTurnModel, SmartTurnTap
from fakeyou.audio.stream_capture import (
    STREAM_FLEET_SLOTS,
    FleetTopology,
    SlotFactories,
    open_stream_fleet,
)
from fakeyou.audio.voice_activity import SlotBinder, VoiceActivityTracker
from fakeyou.catalog.commands import Command
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.catalog.exit_codes import TERMINAL_EXIT_CODES, ExitCode
from fakeyou.conversation.meeting_turns import MeetingTurns
from fakeyou.conversation.moments import ModelMomentJudge, MomentDetector
from fakeyou.conversation.session import MeetingAudio, MeetingConversation, SessionResult
from fakeyou.conversation.turn_graph import ConversationPhase
from fakeyou.foundation.participation import PROACTIVE_LEVELS, effective_participation_level
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.identity.identity import SpeakerRegistry
from fakeyou.meet.browser import profile_lock
from fakeyou.meet.command_ledger import CommandRecord
from fakeyou.memory.ingestion import meeting_windows
from fakeyou.memory.persona import memory_group_for, speech_keywords
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.observability.faults import FaultReporter
from fakeyou.observability.journal import Journal, JournalFile, journal_path
from fakeyou.observability.model_inputs import journal_model_inputs
from fakeyou.observability.provider_faults import FaultEvidence, ProviderFault, classify_exception
from fakeyou.orchestration.assembly import (
    AgentWiring,
    TurnBehavior,
    VoiceprintLive,
    build_source_registry,
    open_conversation,
    open_voiceprint,
    stop_signal_handlers,
)
from fakeyou.orchestration.commands import CommandRunner
from fakeyou.orchestration.join_context import PreparedJoin, guard_join, prepare_join
from fakeyou.orchestration.join_preflight import preflight_join
from fakeyou.orchestration.join_types import IngestResume, JoinOutcome, JoinPorts, JoinRequest
from fakeyou.orchestration.kernel_port import KernelPort
from fakeyou.orchestration.perception import PerceptionStack, create_perception_stack
from fakeyou.orchestration.providers import (
    create_embedder,
    create_turn_judge_model,
    preflight_hosts,
)
from fakeyou.orchestration.runtime import SessionWiring
from fakeyou.orchestration.spoken_log import SpokenLog
from fakeyou.orchestration.transcript import (
    DrainOptions,
    LiveScoring,
    TranscriptSinks,
    build_transcript_callback,
)
from fakeyou.orchestration.turn_feed import EarlyCommit, TurnFeed
from fakeyou.perception.percepts import IncomingChat, ParticipantRef
from fakeyou.perception.roster import MeetRoster
from fakeyou.persistence.audio_persist import SlotAudioWriter
from fakeyou.persistence.brief import MeetingContext, context_path
from fakeyou.persistence.ingestion_status import (
    IngestionStatus,
    finalized_prefix,
    record_lock,
    status_path,
    write_status,
)
from fakeyou.persistence.layout import MeetingDir
from fakeyou.persistence.record import ChatFields, MeetingRecord, ResumeEntry, load_meeting_record


@dataclass(slots=True)
class _JoinRun:
    journal: Journal
    faults: FaultReporter
    record: MeetingRecord
    resuming: bool = False
    context_reused: bool = False
    graphiti: Graphiti | None = None
    session_result: SessionResult | None = None
    pending_error: FakeYouError | None = None
    conversation: MeetingTurns | None = None
    voiceprint_live: VoiceprintLive | None = None
    voice_activity: VoiceActivityTracker | None = None
    commands: CommandRunner | None = None
    perception: PerceptionStack | None = None
    moments: MomentDetector | None = None
    audio_factory: Callable[[], AbstractAsyncContextManager[MeetingAudio]] | None = None
    ingest_requested: bool = False
    ingestion_outcome: str = "not_requested"
    record_error: str | None = None
    exit_code: ExitCode = ExitCode.FAILURE
    final_exit: ExitCode = ExitCode.FAILURE
    kernel: KernelPort | None = None
    on_playback: Callable[[PlaybackEvent], None] | None = None
    spoken: SpokenLog = field(init=False)

    def __post_init__(self) -> None:
        self.spoken = SpokenLog(self.journal, self.record)


def _write_pending_status(
    prepared: PreparedJoin, faults: FaultReporter
) -> tuple[bool, str, str | None]:
    ingest_requested = prepared.profile is not None and prepared.profile.ingest_transcripts
    ingestion_outcome = "pending" if ingest_requested else "not_requested"
    record_error: str | None = None
    group_id = (
        prepared.profile.memory_group
        if prepared.profile is not None
        else memory_group_for(prepared.config.owner_id, prepared.config.twin_id)
    )
    try:
        write_status(
            status_path(prepared.record_path),
            IngestionStatus(
                meeting_id=prepared.config.meeting_id,
                group_id=group_id,
                status="pending" if ingest_requested else "not_requested",
                updated_at=datetime.now(UTC),
            ),
        )
    except OSError as error:
        faults.record(classify_exception("meeting_record", error))
        record_error = f"ingestion status not written: {type(error).__name__}"
        ingestion_outcome = "unknown"
    return ingest_requested, ingestion_outcome, record_error


def _open_join_resources(
    prepared: PreparedJoin,
    resources: AsyncExitStack,
    *,
    resuming: bool,
    context_reused: bool,
) -> _JoinRun:
    journal = Journal(
        prepared.config.meeting_id,
        file=JournalFile(
            journal_path(prepared.request.settings.paths.journal_dir, prepared.config.meeting_id)
        ),
    )
    journal.trace_id = prepared.request.trace_id
    resources.callback(journal.close)
    faults = FaultReporter(journal=journal)
    ingest_requested, ingestion_outcome, record_error = _write_pending_status(prepared, faults)
    record = MeetingRecord(
        prepared.record_path, faults=faults, journal=journal, attempt_id=prepared.request.attempt_id
    )
    resources.callback(record.close)
    if resuming:
        attempt = _resume_attempt(prepared.record_path)
        journal.record(
            "session_resumed",
            source="cli",
            attempt=attempt,
            attempt_id=prepared.request.attempt_id,
        )
        record.add_resume(attempt=attempt)
    if prepared.meeting_context is not None:
        journal.record(
            "brief_recorded",
            source="cli",
            **_brief_metadata(prepared.meeting_context, reused=context_reused),
        )
    return _JoinRun(
        journal=journal,
        faults=faults,
        record=record,
        resuming=resuming,
        context_reused=context_reused,
        ingest_requested=ingest_requested,
        ingestion_outcome=ingestion_outcome,
        record_error=record_error,
        on_playback=prepared.request.on_playback,
    )


async def _open_join_memory(
    prepared: PreparedJoin, run: _JoinRun, resources: AsyncExitStack, ports: JoinPorts
) -> None:
    if not (prepared.request.memory and prepared.profile is not None):
        return
    try:
        run.graphiti = await resources.enter_async_context(
            ports.open_memory(prepared.request.settings)
        )
    except ProviderFault as fault:
        run.faults.record(
            ProviderFault(
                fault.source,
                fault.kind,
                evidence=FaultEvidence(status=fault.status),
                operation=fault.operation,
            )
        )
        run.session_result = SessionResult(
            "ended",
            "infra_failure",
            ErrorCode.MEMORY_UNAVAILABLE.value,
            run.faults.report(),
        )


def share_roster(registry: SpeakerRegistry, kernel: KernelPort, roster: MeetRoster) -> None:
    kernel.roster(roster)
    people = roster.people()
    registry.update_roster(people)
    registry.note_roster({"id": device, "name": name} for device, name in people.items() if name)
    registry.note_audio_sources(roster.audio_sources())


def _note_own_chat(run: _JoinRun, you: ParticipantRef, record: CommandRecord) -> None:
    message_id = f"twin-{record.command_id}"
    if run.perception is not None:
        run.perception.timeline.add_chat(
            IncomingChat(
                message_id=message_id,
                sender=you,
                text=record.text,
                sent_at=datetime.now(UTC),
                own=True,
            )
        )
        return
    run.record.add_chat(
        ChatFields(
            ref=message_id,
            message_id=message_id,
            sender_id=you.participant_id,
            sender=you.name,
            text=record.text,
            sent_at=datetime.now(UTC),
            own=True,
        )
    )


def _own_action_sink(prepared: PreparedJoin, run: _JoinRun) -> Callable[[CommandRecord], None]:
    perception = run.perception
    profile = prepared.profile
    name = str(profile.display_name) if profile is not None else "You"
    you = ParticipantRef(ref="you", participant_id="twin", name=name)

    def sink(record: CommandRecord) -> None:
        if record.kind == "send_chat":
            if record.state == "effect_observed":
                _note_own_chat(run, you, record)
            return
        if perception is None:
            return
        detail = f"{record.kind} {record.text} {record.state}".replace("  ", " ")
        perception.timeline.add_signal("own_action", you, datetime.now(UTC), detail=detail)

    return sink


def _build_join_layers(
    prepared: PreparedJoin, run: _JoinRun, resources: AsyncExitStack
) -> SpeakerRegistry:
    registry = SpeakerRegistry(capacity=STREAM_FLEET_SLOTS)
    run.kernel = KernelPort.for_meeting(
        prepared.config.meeting_id, journal=run.journal, attempt_id=run.record.attempt_id
    )
    run.voiceprint_live = resources.enter_context(open_voiceprint(prepared.request.settings))
    run.voice_activity = (
        VoiceActivityTracker(registry=registry)
        if prepared.request.settings.conversation.voice_labels_enabled
        and prepared.request.audio_enabled
        else None
    )
    run.perception = create_perception_stack(
        prepared.request.settings,
        journal=run.journal,
        record=run.record,
        screens_dir=MeetingDir.from_record_path(prepared.record_path).screens_dir,
        on_roster=partial(share_roster, registry, run.kernel),
    )
    if prepared.config.meet_actions_enabled and prepared.request.conversation_enabled:
        run.commands = CommandRunner(
            prepared.record_path,
            meeting_id=prepared.config.meeting_id,
            kernel=run.kernel,
            chat_per_minute=prepared.request.settings.conversation.meet_chat_per_minute,
            journal=run.journal,
        )
        run.commands.on_settled = _own_action_sink(prepared, run)
        run.commands.recover()
    return registry


async def _open_join_conversation(
    prepared: PreparedJoin, run: _JoinRun, resources: AsyncExitStack
) -> None:
    def log_transition(
        from_phase: ConversationPhase, to_phase: ConversationPhase, detail: str
    ) -> None:
        run.journal.record(
            "conversation_transitioned",
            source="agent",
            from_phase=from_phase,
            to_phase=to_phase,
            detail=detail,
        )

    if not (prepared.request.conversation_enabled and run.session_result is None):
        return
    run.conversation = await resources.enter_async_context(
        open_conversation(
            prepared.request.settings,
            prepared.config,
            agent=AgentWiring(
                profile=prepared.profile,
                brief=prepared.brief,
                owner_model=prepared.owner_model,
                graphiti=run.graphiti,
                perception=run.perception.context if run.perception is not None else None,
                history=run.record,
            ),
            behavior=TurnBehavior(
                on_transition=log_transition,
                wake_phrases=list(prepared.identity.wake_phrases),
                twin_names=list(prepared.identity.twin_names),
                owner_names=prepared.identity.owner_names,
                barge_in=prepared.request.barge_in,
                commands=run.commands,
                kernel=run.kernel,
                others_speaking=(
                    run.voice_activity.others_speaking if run.voice_activity is not None else None
                ),
                presence=run.kernel.presence if run.kernel is not None else None,
                on_recall=lambda refs: (
                    run.moments.note_recalled(refs) if run.moments is not None else None
                ),
            ),
            diagnostics=Diagnostics(faults=run.faults, journal=run.journal),
        )
    )
    _record_twin_identity(prepared, run)
    await _open_moment_detector(prepared, run)


def _record_twin_identity(prepared: PreparedJoin, run: _JoinRun) -> None:
    identity = prepared.identity
    run.journal.record(
        "twin_identity_resolved",
        source="agent",
        roster_name=identity.roster_name,
        display_name=identity.display_name,
        twin_names=list(identity.twin_names),
        owner_names=list(identity.owner_names),
        wake_phrases=list(identity.wake_phrases),
    )
    if identity.diverges:
        run.journal.record(
            "twin_identity_diverged",
            source="agent",
            roster_name=identity.roster_name,
            display_name=identity.display_name,
        )


async def _open_moment_detector(prepared: PreparedJoin, run: _JoinRun) -> None:
    settings = prepared.request.settings
    attention = settings.perception.attention
    if (
        run.conversation is None
        or effective_participation_level(
            getattr(prepared.config, "participation_level", None),
            attention_enabled=attention.enabled,
        )
        not in PROACTIVE_LEVELS
        or not (attention.enabled and attention.transcript_moments)
    ):
        return
    embedder = create_embedder(settings)

    async def embed_texts(texts: Sequence[str]) -> list[list[float]]:
        assert embedder is not None
        return await embedder.aembed_documents(list(texts))

    detector = MomentDetector(
        registry=build_source_registry(prepared.brief, prepared.owner_model),
        judge=ModelMomentJudge(
            journal_model_inputs(create_turn_judge_model(settings), run.journal, "judge"),
            timeout_seconds=settings.turn_judge.timeout_seconds,
        ),
        embed=embed_texts if embedder is not None else None,
        twin_names=prepared.identity.twin_names,
        owner_names=prepared.identity.owner_names,
        similarity_threshold=attention.similarity_threshold,
        moment_confidence=attention.moment_confidence,
        unanswered_seconds=attention.unanswered_seconds,
        journal=run.journal,
    )
    await detector.prepare()
    run.moments = detector
    run.conversation.bind_moments(
        detector, max_interjections_per_10min=attention.max_interjections_per_10min
    )


def _log_playback_event(run: _JoinRun, event: PlaybackEvent) -> None:
    if run.kernel is not None:
        run.kernel.playback(event)
    if run.voice_activity is not None and event.kind != "playback_audio_started":
        run.voice_activity.observe_self_speech(active=event.kind == "playback_started")
    run.spoken.observe(event)
    if run.on_playback is not None:
        run.on_playback(event)


def _moment_observer(run: _JoinRun) -> Callable[[TranscriptEvent], Awaitable[None]] | None:
    detector = run.moments
    if detector is None:
        return None

    async def observe(event: TranscriptEvent) -> None:
        await detector.observe(event, now=time.monotonic())

    return observe


def _smart_turn_tap(
    run: _JoinRun, on_turn_end: Callable[[float], Awaitable[None]]
) -> SmartTurnTap | None:
    try:
        return SmartTurnTap(SmartTurnModel(), on_turn_end, journal=run.journal)
    except (OSError, RuntimeError, ValueError) as error:
        run.faults.record(classify_exception("audio", error, operation="smart_turn_model"))
        return None


def _build_audio_factory(
    prepared: PreparedJoin, run: _JoinRun, resources: AsyncExitStack, registry: SpeakerRegistry
) -> None:
    log_playback = partial(_log_playback_event, run)
    stream_binder = SlotBinder(capacity=STREAM_FLEET_SLOTS, registry=registry)
    judge = prepared.request.settings.turn_judge
    per_stream = prepared.request.settings.conversation.per_stream_enabled
    transcript = build_transcript_callback(
        sinks=TranscriptSinks(
            journal=run.journal,
            record=run.record,
            faults=run.faults,
            kernel=run.kernel,
            live=prepared.request.on_transcript_final,
        ),
        binder=stream_binder,
        voice_activity=run.voice_activity,
        scoring=LiveScoring(run.voiceprint_live, registry),
        options=DrainOptions(per_stream_enabled=per_stream),
    )
    prosody = judge.smart_turn_enabled and judge.early_commit_enabled and not per_stream
    if run.conversation is not None and run.kernel is not None:
        feed = TurnFeed(
            run.conversation.actor,
            journal=run.journal,
            faults=run.faults,
            early=(
                EarlyCommit(
                    judge.commit_hold_seconds,
                    transcript.early_event,
                    prosody_threshold=judge.smart_turn_threshold,
                    prosody_expected=prosody,
                )
                if judge.early_commit_enabled and not per_stream
                else None
            ),
            on_final=_moment_observer(run),
        )
        feed.attach(run.kernel)
        resources.push_async_callback(feed.close)

    audio_recorder: SlotAudioWriter | None = None
    if (
        prepared.request.settings.audio.persist_enabled
        and prepared.request.settings.conversation.per_stream_enabled
    ):
        audio_recorder = SlotAudioWriter(
            MeetingDir.from_record_path(prepared.record_path).audio_dir, journal=run.journal
        )
        resources.callback(audio_recorder.close)
    if not prepared.request.audio_enabled:
        return
    stt_keywords = (
        speech_keywords(prepared.profile, prepared.identity.twin_names)
        if prepared.profile is not None
        else prepared.identity.twin_names or None
    )
    audio_callbacks = StreamCallbacks(
        transcript, transcript.on_interim, transcript.on_vad, log_playback
    )
    audio_diagnostics = Diagnostics(faults=run.faults, journal=run.journal)
    audio_policy = StreamPolicy(
        timing=DeafTiming(
            deaf_window_seconds=prepared.config.audio_health.deaf_window_seconds,
            deaf_grace_seconds=prepared.config.audio_health.deaf_grace_seconds,
        ),
        speech=SpeechPipelineSettings(
            stt_settings=prepared.request.settings.stt,
            stt_keywords=stt_keywords,
            tts_settings=prepared.request.settings.tts,
            tts_fallback=prepared.request.settings.tts_fallback,
            speech_language=prepared.request.settings.speech.language,
        ),
    )
    if per_stream:
        run.audio_factory = partial(
            open_stream_fleet,
            topology=FleetTopology(stream_binder, STREAM_FLEET_SLOTS, audio_recorder),
            callbacks=audio_callbacks,
            factories=SlotFactories(
                turn_tap=(
                    run.voiceprint_live.tap_for_slot if run.voiceprint_live is not None else None
                )
            ),
            diagnostics=audio_diagnostics,
            policy=audio_policy,
        )
    else:
        smart_turn = None
        if prosody and run.conversation is not None:
            smart_turn = _smart_turn_tap(run, transcript.on_turn_end)
            if smart_turn is not None:
                resources.push_async_callback(smart_turn.close)
        run.audio_factory = partial(
            open_meeting_audio,
            callbacks=audio_callbacks,
            components=StreamComponents(
                voice_activity=run.voice_activity,
                turn_tap=(run.voiceprint_live.tap if run.voiceprint_live is not None else None),
                smart_turn=smart_turn,
            ),
            diagnostics=audio_diagnostics,
            policy=audio_policy,
        )


async def _drive_join_session(
    prepared: PreparedJoin, run: _JoinRun, stop: asyncio.Event, ports: JoinPorts
) -> SessionResult:
    if run.session_result is not None:
        return run.session_result
    preflight_kwargs: dict[str, Any] = (
        {
            "preflight_hosts": preflight_hosts(
                prepared.request.settings,
                reply=prepared.request.conversation_enabled,
                memory=prepared.request.memory,
            ),
            "preflight_budget_seconds": prepared.config.preflight.budget_seconds,
        }
        if prepared.request.audio_enabled
        else {}
    )
    try:
        result = await ports.run_session(
            prepared.config,
            SessionWiring(
                stop=stop,
                open_audio=run.audio_factory,
                initial_speech=prepared.request.initial_speech
                if effective_participation_level(
                    getattr(prepared.config, "participation_level", None),
                    attention_enabled=prepared.config.attention.enabled,
                )
                != "observer"
                else None,
                conversation=cast(MeetingConversation, run.conversation),
                faults=run.faults,
                journal=run.journal,
                voice_activity=run.voice_activity,
                commands=run.commands,
                perception=run.perception,
                on_phase=prepared.request.on_phase,
                moments=run.moments,
                kernel=run.kernel,
                **preflight_kwargs,
            ),
        )
    except FakeYouError as error:
        run.pending_error = error
        result = SessionResult(
            "ended",
            ("infra_failure" if error.exit_code is ExitCode.INFRA_FAILURE else "browser_failure"),
            error.code.value,
            run.faults.report(),
        )
    run.session_result = result
    return result


def _write_final_ingestion_status(prepared: PreparedJoin, run: _JoinRun) -> None:
    if (
        prepared.profile is None
        or not prepared.profile.ingest_transcripts
        or run.record_error is not None
    ):
        return
    try:
        digest, byte_count = finalized_prefix(prepared.record_path)
        finalized = load_meeting_record(prepared.record_path)
        window_count = len(
            meeting_windows(
                finalized,
                window_utterances=prepared.request.settings.memory.ingestion.window_utterances,
                window_seconds=prepared.request.settings.memory.ingestion.window_seconds,
            )
        )
        write_status(
            status_path(prepared.record_path),
            IngestionStatus(
                meeting_id=prepared.config.meeting_id,
                group_id=prepared.profile.memory_group,
                status="pending",
                windows=window_count,
                record_sha256=digest,
                record_bytes=byte_count,
                updated_at=datetime.now(UTC),
            ),
        )
    except (OSError, ValueError) as error:
        run.faults.record(classify_exception("meeting_record", error))


def _finalize_join_record(prepared: PreparedJoin, run: _JoinRun, result: SessionResult) -> None:
    run.exit_code = (
        ExitCode.FAILURE
        if result.terminal_reason is None
        else TERMINAL_EXIT_CODES[result.terminal_reason]
    )
    run.journal.record(
        "session_finished",
        source="cli",
        phase=result.phase,
        terminal_reason=result.terminal_reason,
        exit_code=run.exit_code,
        detail=result.detail or None,
    )
    try:
        run.record.close()
    except OSError as error:
        run.faults.record(classify_exception("meeting_record", error))
        if run.record_error is None:
            run.record_error = f"meeting record not finalized: {type(error).__name__}"
    _write_final_ingestion_status(prepared, run)
    if run.ingest_requested:
        run.ingestion_outcome = "pending" if run.record_error is None else "unknown"
    elif run.ingestion_outcome != "unknown":
        run.ingestion_outcome = "not_requested"
    run.final_exit = run.exit_code
    if run.record_error is not None and run.final_exit == 0:
        run.final_exit = ExitCode.FAILURE
    if run.pending_error is not None:
        run.final_exit = run.pending_error.exit_code
    run.journal.record(
        "cli_exited",
        source="cli",
        terminal_reason=result.terminal_reason,
        exit_code=run.final_exit,
    )


def _brief_metadata(context: MeetingContext, *, reused: bool) -> dict[str, Any]:
    brief = context.brief
    return {
        "brief_sha256": context.brief_sha256,
        "persona_sha256": context.persona_sha256,
        "owner_model_version": context.owner_model_version,
        "owner_model_sha256": context.owner_model_sha256,
        "knowledge_scope": brief.knowledge_scope,
        "permissions": sorted(brief.permissions),
        "agenda_count": len(brief.agenda),
        "objective_count": len(brief.objectives),
        "approved_fact_count": len(brief.approved_facts),
        "question_count": len(brief.questions),
        "objective_ids": [item.id for item in brief.objectives],
        "question_ids": [item.id for item in brief.questions],
        "reused": reused,
    }


def _resume_attempt(record_path: Path) -> int:
    try:
        entries = load_meeting_record(record_path)
    except (OSError, ValueError):
        return 2
    return sum(isinstance(entry, ResumeEntry) for entry in entries) + 2


def resume_command(resume: IngestResume | None) -> str | None:
    if resume is None:
        return None
    return shlex.join([*shlex.split(Command.MEMORY_INGEST), "--meeting-id", resume.meeting_id])


async def run_join_session(request: JoinRequest, ports: JoinPorts) -> JoinOutcome:
    preflight_join(request)
    prepared = await prepare_join(request)
    stop = asyncio.Event()
    with stop_signal_handlers(stop) as signal_handlers:
        with ExitStack() as guards:
            if request.profile_dir:
                guards.enter_context(profile_lock(Path(request.profile_dir)))
            with record_lock(prepared.record_path, purpose="meeting"):
                resuming, context_reused = await guard_join(prepared)
                async with AsyncExitStack() as resources:
                    run = _open_join_resources(
                        prepared, resources, resuming=resuming, context_reused=context_reused
                    )
                    await _open_join_memory(prepared, run, resources, ports)
                    registry = _build_join_layers(prepared, run, resources)
                    if run.kernel is not None:
                        await resources.enter_async_context(run.kernel.running())
                    run.journal.record(
                        "signal_handlers_bound",
                        source="cli",
                        signals=list(signal_handlers.installed),
                        unavailable=list(signal_handlers.unavailable),
                    )
                    await _open_join_conversation(prepared, run, resources)
                    _build_audio_factory(prepared, run, resources, registry)
                    result = await _drive_join_session(prepared, run, stop, ports)
                    _finalize_join_record(prepared, run, result)
    return _join_outcome(prepared, run, result)


def _join_outcome(prepared: PreparedJoin, run: _JoinRun, result: SessionResult) -> JoinOutcome:
    persona = prepared.request.identity.persona_path
    meeting_context = prepared.meeting_context
    return JoinOutcome(
        meeting_id=prepared.config.meeting_id,
        session=result,
        error_code=run.pending_error.code if run.pending_error is not None else None,
        session_completed=run.exit_code == ExitCode.SUCCESS,
        ingestion_outcome=run.ingestion_outcome,
        record_error=run.record_error,
        brief_sha256=meeting_context.brief_sha256 if meeting_context is not None else None,
        context_path=context_path(prepared.record_path) if meeting_context is not None else None,
        ingest_resume=IngestResume(
            meeting_id=prepared.config.meeting_id,
            persona=persona,
            owner_id=prepared.config.owner_id,
            twin_id=prepared.config.twin_id,
        )
        if run.ingestion_outcome == "pending" and persona is not None
        else None,
        exit_code=run.final_exit,
    )
