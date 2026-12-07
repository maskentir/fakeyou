import asyncio
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Coroutine
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Any, cast

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from fakeyou.audio.audio import MeetingAudioError, SupportsKeywords
from fakeyou.audio.stream_capture import (
    CaptureDrainLoop,
    DrainPolling,
    StreamRegistry,
    SupportsCaptureRegistry,
    load_capture_script,
)
from fakeyou.audio.voice_activity import (
    VoiceActivityLoop,
    VoiceActivityTracker,
    load_voice_activity_script,
)
from fakeyou.catalog.errors import FakeYouError
from fakeyou.conversation.moments import MomentDetector
from fakeyou.conversation.session import (
    ConversationError,
    MeetingAudio,
    MeetingConversation,
    SessionConfig,
    SessionResult,
    SupportsAdmission,
    SupportsMaintenance,
)
from fakeyou.conversation.state import LifecycleState
from fakeyou.foundation.invariants import (
    AGENT_MIC_SOURCE_NAME,
    LEAVE_BUDGET_SECONDS,
    MEETING_SINK_NAME,
)
from fakeyou.foundation.taxonomy import PublicPhase, TerminalReason
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.meet.browser import BrowserLaunch, open_direct_page, stable_fingerprint_seed
from fakeyou.meet.meet import (
    CALL_CONTROLS_TIMEOUT_SECONDS,
    DEFAULT_MEET_SIGNALS,
    CallObservation,
    ControlsClock,
    ControlsWait,
    GuestJoinRequest,
    JoinPolling,
    JoinResult,
    JoinStatus,
    MeetSignals,
    disable_meeting_camera,
    enable_meeting_microphone,
    leave_meeting,
    meet_display_name,
    observe_call_state,
    request_guest_join,
    wait_for_mic_control,
)
from fakeyou.meet.participant_observer import (
    DEFAULT_PARTICIPANT_SCHEDULE,
    QUERY_METHOD_MINING,
    ParticipantEvidenceWriter,
    ParticipantObserver,
    observer_epoch,
)
from fakeyou.meet.watchdog import UIWatchdog, WatchdogCheck, dismiss_notices
from fakeyou.observability.cleanup import TeardownStack, close_safely
from fakeyou.observability.faults import (
    ConsumerSink,
    FaultReporter,
    bounded_traceback,
    capture_error,
    until_stopped,
)
from fakeyou.observability.journal import Journal
from fakeyou.observability.provider_faults import (
    ProviderFault,
    classify_exception,
    trim_detail,
)
from fakeyou.orchestration.call_state import (
    DRAIN_STALE_SECONDS,
    merge_call_state,
    protocol_call_state,
)
from fakeyou.orchestration.commands import CommandRunner
from fakeyou.orchestration.kernel_port import KernelPort
from fakeyou.orchestration.lifecycle import (
    JoinAttempt,
    JoinRetry,
    JoinStep,
    LifecycleAttribution,
    LifecycleEventKind,
    LifecycleUpdate,
    SessionLifecycle,
    apply_transition,
    initial_lifecycle_state,
    run_lifecycle,
)
from fakeyou.orchestration.perception import PerceptionStack
from fakeyou.orchestration.preflight import ProbeResult, run_preflight
from fakeyou.orchestration.presence import PROTOCOL_STALE_SECONDS, AloneClock
from fakeyou.perception.percepts import ChatLine, ScreenSegment
from fakeyou.perception.roster import MeetRoster
from fakeyou.perception.sensors import (
    DEFAULT_PERCEPTION_SCHEDULE,
    PerceptionDrain,
    load_perception_script,
)
from fakeyou.perception.timeline import ChatReceived, ScreenRead, ScreenShown, TimelineEvent
from fakeyou.session.contracts import ChatObserved
from fakeyou.speech.contract import speak_no_visual


@asynccontextmanager
async def session_resources(faults: FaultReporter | None) -> AsyncIterator[TeardownStack]:
    stack = TeardownStack(faults=faults)
    try:
        yield stack
    finally:
        await stack.aclose()


def _fault_report(faults: FaultReporter | None) -> dict[str, Any] | None:
    return faults.report() if faults is not None else None


def _failure_detail(error: BaseException) -> str:
    return trim_detail(str(error)) or type(error).__name__


def _fault_suffix(faults: FaultReporter | None) -> str:
    reported = faults.report() if faults is not None else None
    if not reported:
        return ""
    top = reported["faults"]["kinds"][0]
    return f" [{top['source']}_degraded: {top['kind']}x{top['count']}]"


_JOIN_EVENTS: dict[JoinStatus, tuple[LifecycleEventKind, LifecycleAttribution]] = {
    "admitted": ("admitted", "host_action"),
    "denied": ("denied", "host_action"),
    "blocked": ("blocked", "system_fault"),
    "timeout": ("lobby_timed_out", "system_fault"),
    "aborted": ("owner_stopped", "owner_action"),
    "failed": ("browser_failed", "system_fault"),
    "ended": ("meeting_ended", "host_action"),
}


def _terminal_result(
    phase: PublicPhase,
    terminal_reason: TerminalReason | None,
    detail: str,
    faults: FaultReporter | None,
) -> SessionResult:
    return SessionResult(
        phase, terminal_reason, detail + _fault_suffix(faults), _fault_report(faults)
    )


_STOPPED_BEFORE_JOIN = "owner stopped before guest join"
_STOPPED_BEFORE_RETRY = "owner stopped before join retry"
OBSERVATION_GRACE_SECONDS = 60.0
REJOIN_LIMIT = 3
REJOIN_WINDOW_SECONDS = 600.0
REJOIN_DELAY_SECONDS = 2.0
REJOIN_DELAY_CAP_SECONDS = 8.0
BLOCKED_REJOIN_SECONDS = 30.0
REJOIN = "the browser crashed and the twin joins again"
DOM_PRESENCE_FRESH_SECONDS = 30.0
NOTICE_DISMISS_SECONDS = 2.0


@dataclass(slots=True)
class MonitorScan:
    next_scan: float
    remote_participants: int | None
    presence_at: float
    failing_since: float | None = None
    hard_failures: int = 0


_LIVE_PHASES: tuple[PublicPhase, ...] = ("admitted", "active")


def _chat_event(line: ChatLine) -> TranscriptEvent:
    return TranscriptEvent(
        id=line.ref,
        timestamp=line.sent_at.isoformat(),
        source="meeting_chat",
        text=line.text,
        finalized=True,
        participant_id=line.sender.participant_id,
        speaker_evidence_id=None,
        display_claim=line.sender.name or None,
    )


@dataclass
class MeetingWorker:
    config: SessionConfig
    page: Page
    stop: asyncio.Event
    signals: MeetSignals
    sleep: Callable[[float], Awaitable[None]]
    monotonic: Callable[[], float]
    open_audio: Callable[[], AbstractAsyncContextManager[MeetingAudio]] | None = None
    initial_speech: str | None = None
    conversation: MeetingConversation | None = None
    audio: MeetingAudio | None = None
    faults: FaultReporter | None = None
    journal: Journal | None = None
    observer: ParticipantObserver | None = None
    voice_activity: VoiceActivityTracker | None = None
    voice_loop: VoiceActivityLoop | None = None
    capture_drain: CaptureDrainLoop | None = None
    capture_registry: StreamRegistry | None = None
    perception: PerceptionStack | None = None
    perception_drain: PerceptionDrain | None = None
    perception_sync_watched: bool = False
    on_phase: Callable[[PublicPhase], None] | None = None
    moments: MomentDetector | None = None
    commands: CommandRunner | None = None
    kernel: KernelPort | None = None
    detail: str = ""
    base: LifecycleState | None = None
    working: LifecycleState | None = None
    admitted_at: float | None = None
    disconnected_from: PublicPhase | None = None
    fresh_browser: bool = False
    browser_lost: Callable[[], bool] = field(default=lambda: False)
    origin_kind: LifecycleEventKind | None = None
    origin_attribution: LifecycleAttribution | None = None
    admission: JoinResult | None = None
    admission_detected_at: float | None = None
    join_started: float | None = None
    presence: AloneClock = field(init=False)
    end_screen: str | None = None
    moment_tasks: set[asyncio.Task[None]] = field(init=False, default_factory=set)
    _events_watched: bool = False
    _shared_roster_listener: Callable[[MeetRoster], None] | None = None
    _roster_watched: bool = False

    def __post_init__(self) -> None:
        self.presence = AloneClock(leave_after_seconds=self.config.meeting.alone_leave_seconds)
        self.begin(
            initial_lifecycle_state(
                self.config.owner_id, self.config.twin_id, self.config.meeting_id
            )
        )

    def begin(self, state: LifecycleState) -> None:
        self.base = state
        self.working = cast(
            LifecycleState,
            {**state, "external_effects": list(state["external_effects"])},
        )

    def _state(self) -> LifecycleState:
        if self.working is None:
            raise RuntimeError("lifecycle step ran without a begin")
        return self.working

    def phase_now(self) -> PublicPhase:
        return self._state()["phase"]

    def _commit(self) -> LifecycleUpdate:
        if self.base is None:
            raise RuntimeError("lifecycle step committed without a begin")
        before = self.base
        after = self._state()
        update: LifecycleUpdate = {}
        if after["phase"] != before["phase"]:
            update["phase"] = after["phase"]
        if after["terminal_reason"] != before["terminal_reason"]:
            update["terminal_reason"] = after["terminal_reason"]
        if after["external_effects"] != before["external_effects"]:
            update["external_effects"] = after["external_effects"]
        return update

    def _send(
        self, kind: LifecycleEventKind, attribution: LifecycleAttribution, detail: str
    ) -> None:
        state = self._state()
        update = apply_transition(state, kind, attribution, previous=self.disconnected_from)
        if update:
            self.working = cast(LifecycleState, {**state, **update})
            if self.on_phase is not None and self.working["phase"] != state["phase"]:
                self.on_phase(self.working["phase"])
        self.detail = detail

    def _join_request(self) -> GuestJoinRequest:
        return GuestJoinRequest(
            link=self.config.link,
            twin_name=meet_display_name(self.config.twin_name),
            lobby_timeout_seconds=self.config.meeting.lobby_timeout_seconds,
            poll_interval_seconds=self.config.meeting.join_poll_seconds,
        )

    def _probe_scripts(self) -> tuple[str, ...]:
        return (
            ((load_voice_activity_script(),) if self.voice_activity is not None else ())
            + ((load_capture_script(),) if self.config.conversation.per_stream_enabled else ())
            + ((load_perception_script(),) if self.perception is not None else ())
        )

    async def prepare(self, state: LifecycleState) -> LifecycleUpdate:
        self.begin(state)
        self._send("prepared", "owner_action", "meeting session preparing")
        return self._commit()

    async def join(self, state: LifecycleState, attempt: JoinAttempt) -> JoinStep:
        self.begin(state)
        if attempt.number == 1:
            self.join_started = self.monotonic()
            if self.stop.is_set():
                self._send("owner_stopped", "owner_action", _STOPPED_BEFORE_JOIN)
                stopped = JoinResult(status="aborted", detail=_STOPPED_BEFORE_JOIN)
                return JoinStep(stopped, self._commit())
        self._send("join_requested", "owner_action", "worker requested guest join")
        if self.stop.is_set():
            stopped = JoinResult(status="aborted", detail=_STOPPED_BEFORE_RETRY)
            return self._settle_join(stopped, attempts=attempt.number - 1)
        if attempt.number == 1:
            self.record("join_requested", source="runtime")
        self.watch_perception_sync()
        result = await self._attempt_guest_join()
        if attempt.retries(result):
            if not self.stop.is_set():
                return JoinStep(result, {})
            result = JoinResult(status="aborted", detail=_STOPPED_BEFORE_RETRY)
        return self._settle_join(result, attempts=attempt.number)

    async def _attempt_guest_join(self) -> JoinResult:
        outcome = await until_stopped(
            request_guest_join(
                self.page,
                self._join_request(),
                self.signals,
                JoinPolling(self.sleep, self.monotonic, self.stop.is_set, self.protocol_admitted),
                self._probe_scripts(),
            ),
            self.stop,
        )
        if outcome is None:
            return JoinResult(status="aborted", detail="owner stopped guest join")
        return outcome

    def _settle_join(self, result: JoinResult, *, attempts: int) -> JoinStep:
        started = self.join_started if self.join_started is not None else self.monotonic()
        self.record(
            "join_finished",
            source="runtime",
            status=result.status,
            detail=result.detail,
            duration_ms=(self.monotonic() - started) * 1000,
            audio_ready=self.audio is not None,
            attempts=attempts,
        )
        if result.status == "admitted":
            self.admission = result
            self.admission_detected_at = self.monotonic()
        else:
            kind, attribution = _JOIN_EVENTS[result.status]
            self._send(kind, attribution, result.detail)
        return JoinStep(result, self._commit())

    async def await_admission(self, state: LifecycleState) -> LifecycleUpdate:
        self.begin(state)
        if self.admission is not None:
            self._send("admitted", "host_action", self.admission.detail)
        return self._commit()

    async def activate(self, state: LifecycleState) -> LifecycleUpdate:
        self.begin(state)
        self.admitted_at = self.monotonic()
        if self.perception is not None:
            self.perception.sensors.mark_admitted(datetime.now(UTC))
        if self.audio is None:
            await self.disable_camera_best_effort()
            self._send("activated", "policy", "guest admitted to the call")
            return self._commit()
        try:
            return await self._activate_audio(self.audio)
        except ConversationError as error:
            return await self._finish_audio_failure("conversation_failed", _failure_detail(error))
        except MeetingAudioError as error:
            return await self._finish_audio_failure("audio_failed", _failure_detail(error))

    async def _finish_audio_failure(self, kind: LifecycleEventKind, detail: str) -> LifecycleUpdate:
        audio = self.audio
        self.audio = None
        if audio is not None:
            await close_safely(audio.stop, source="audio", faults=self.faults)
        return await self._finish_commit(kind, "system_fault", detail)

    async def _activate_audio(self, audio: MeetingAudio) -> LifecycleUpdate:
        audio.raise_if_failed()
        if isinstance(audio, SupportsAdmission):
            audio.mark_admitted()
        blocked = await self._prepare_microphone()
        if blocked is not None:
            return blocked
        try:
            enabled = await until_stopped(
                enable_meeting_microphone(self.page, self.sleep), self.stop
            )
        except RuntimeError as error:
            raise MeetingAudioError(f"meeting microphone could not be enabled: {error}") from error
        if enabled is None or self.stop.is_set():
            return await self._stopped_microphone_startup()
        self.record(
            "microphone_enabled", source="runtime", since_admitted_ms=self._since_admitted_ms()
        )
        audio.raise_if_failed()
        await self._start_capture_guarded(enabled=self.config.conversation.per_stream_enabled)
        if self.initial_speech:
            await until_stopped(speak_no_visual(audio, self.initial_speech), self.stop)
            self.initial_speech = None
        if self.stop.is_set():
            await self.close_capture_drain()
            return await self._finish_commit(
                "owner_stopped", "owner_action", "owner stopped conversation startup"
            )
        if self.conversation is not None:
            try:
                self.conversation.bind(audio)
            except ConversationError as error:
                await self.disable_conversation(error)
            else:
                self.conversation.resume()
                self.record("conversation_bound", source="runtime")
        self._send("activated", "policy", "guest admitted and audio live")
        return self._commit()

    async def _prepare_microphone(self) -> LifecycleUpdate | None:
        await self.dismiss_notices_best_effort()
        if self.stop.is_set():
            return await self._stopped_microphone_startup()
        controls = await self._await_mic_control()
        if self.stop.is_set() or controls is None or controls.outcome == "stopped":
            return await self._stopped_microphone_startup()
        if controls.outcome != "ready":
            return await self._finish_audio_failure(
                "browser_failed",
                f"call controls not ready after {CALL_CONTROLS_TIMEOUT_SECONDS} seconds: "
                f"{controls.outcome}; heading: {controls.heading}",
            )
        await self.disable_camera_best_effort()
        if self.stop.is_set():
            return await self._stopped_microphone_startup()
        return None

    async def _stopped_microphone_startup(self) -> LifecycleUpdate:
        return await self._finish_commit(
            "owner_stopped", "owner_action", "owner stopped microphone startup"
        )

    def _since_admitted_ms(self) -> float:
        detected = self.admission_detected_at
        if detected is None:
            detected = self.admitted_at if self.admitted_at is not None else self.monotonic()
        return (self.monotonic() - detected) * 1000

    async def _await_mic_control(self) -> ControlsWait | None:
        admission = self.admission.admission if self.admission is not None else None
        self.record("call_controls_wait_started", source="runtime", admission=admission)
        controls = await until_stopped(
            wait_for_mic_control(
                self.page,
                ControlsClock(
                    self.sleep,
                    self.monotonic,
                    self.stop.is_set,
                    self.config.meeting.join_poll_seconds,
                ),
                self.signals,
            ),
            self.stop,
        )
        if controls is None or controls.outcome == "stopped":
            return controls
        waited_ms = controls.waited_seconds * 1000
        if controls.outcome == "ready":
            self.record(
                "call_controls_detected", source="runtime", admission=admission, waited_ms=waited_ms
            )
        else:
            self.record(
                "call_controls_wait_expired",
                source="runtime",
                admission=admission,
                outcome=controls.outcome,
                waited_ms=waited_ms,
                heading=controls.heading,
            )
        return controls

    async def _finish_commit(
        self, kind: LifecycleEventKind, attribution: LifecycleAttribution, detail: str
    ) -> LifecycleUpdate:
        await self.finish(kind, attribution, detail)
        return self._commit()

    async def monitor(self, state: LifecycleState) -> LifecycleUpdate:
        self.begin(state)
        admitted_at = self.admitted_at if self.admitted_at is not None else self.monotonic()
        try:
            await self.run_monitor(admitted_at)
        except ConversationError as error:
            return await self._finish_audio_failure("conversation_failed", _failure_detail(error))
        except MeetingAudioError as error:
            return await self._finish_audio_failure("audio_failed", _failure_detail(error))
        return self._commit()

    async def leave(self, state: LifecycleState) -> LifecycleUpdate:
        self.begin(state)
        if self.phase_now() != "leaving":
            return self._commit()
        origin_detail = self.detail
        if self.commands is not None and self.commands.left:
            detail = "twin already left the call on request"
            self._send("leave_sent", self.origin_attribution or "policy", detail)
            keeps_origin = self.origin_kind in ("audio_failed", "conversation_failed")
            self.detail = origin_detail if keeps_origin else detail
            return self._commit()
        try:
            async with asyncio.timeout(
                min(LEAVE_BUDGET_SECONDS, self.config.meeting.leave_timeout_seconds)
            ):
                left = await leave_meeting(
                    self.page,
                    self.signals,
                    self.sleep,
                    self.monotonic,
                    self.config.meeting.leave_timeout_seconds,
                )
        except (PlaywrightError, TimeoutError) as error:
            if self.faults is not None:
                self.faults.record(classify_exception("browser", error, operation="leave"))
            self._send("leave_failed", "system_fault", "Meeting leave cleanup failed")
            self.detail = origin_detail
            return self._commit()
        if left.status == "left":
            self._send("leave_sent", self.origin_attribution or "policy", left.detail)
        else:
            self.record("leave_failed", source="runtime", detail=left.detail)
            self._send("leave_failed", "system_fault", left.detail)
        keeps_origin = self.origin_kind in ("audio_failed", "conversation_failed")
        self.detail = origin_detail if keeps_origin else left.detail
        return self._commit()

    async def dismiss_notices_best_effort(self) -> None:
        try:
            async with asyncio.timeout(NOTICE_DISMISS_SECONDS):
                dismissed = await dismiss_notices(self.page)
        except TimeoutError:
            self.record("modal_dismiss_expired", source="browser")
            return
        except (PlaywrightError, TypeError, RuntimeError) as error:
            if self.faults is not None:
                self.faults.record(classify_exception("browser", error, operation="dismiss_modal"))
            return
        for category in dismissed:
            self.record("modal_dismissed", source="browser", detail=category)

    async def disable_camera_best_effort(self) -> None:
        if self.stop.is_set():
            return
        try:
            await until_stopped(disable_meeting_camera(self.page, self.sleep), self.stop)
        except RuntimeError as error:
            if self.faults is not None:
                self.faults.record(classify_exception("browser", error, operation="camera"))

    async def _start_capture_guarded(self, *, enabled: bool) -> None:
        try:
            await self.start_capture_drain(enabled=enabled)
        except RuntimeError as error:
            if self.faults is not None:
                self.faults.record(classify_exception("browser", error, operation="stream_capture"))

    async def start_participant_observer(self) -> None:
        if self.observer is not None:
            return
        if not self.config.participant_evidence_enabled:
            return
        evidence_path = self.config.participant_evidence_path
        if evidence_path is None:
            return
        epoch = observer_epoch(self.config.meeting_id)
        faults = self.faults
        writer = ParticipantEvidenceWriter(
            evidence_path,
            epoch=epoch,
            method=QUERY_METHOD_MINING,
            max_bytes=self.config.conversation.participant_evidence_max_bytes,
            faults=faults,
        )

        def persist(raw: Any, mono_ms: float) -> None:
            try:
                writer.write(raw, mono_ms)
            except OSError as error:
                if faults is not None:
                    faults.record(
                        classify_exception("browser", error, operation="participant_evidence")
                    )

        self.observer = ParticipantObserver(
            self.page,
            on_poll=persist,
            schedule=replace(DEFAULT_PARTICIPANT_SCHEDULE, monotonic=self.monotonic),
            sinks=ConsumerSink(faults=self.faults, journal=self.journal),
        )
        await self.observer.start()
        self.record(
            "participant_observer_started",
            source="runtime",
            method=QUERY_METHOD_MINING,
            epoch=epoch,
        )

    async def close_participant_observer(self) -> None:
        if self.observer is not None:
            await close_safely(self.observer.close, source="browser", faults=self.faults)
            self.record(
                "participant_observer_stopped",
                source="runtime",
                polls=self.observer.polls,
                poll_failures=self.observer.poll_failures,
                last_poll_error=self.observer.last_poll_error,
            )
            self.observer = None

    async def start_voice_activity(self) -> None:
        if self.voice_loop is not None or self.voice_activity is None:
            return
        self.voice_loop = VoiceActivityLoop(
            self.page,
            self.voice_activity,
            sinks=ConsumerSink(faults=self.faults, journal=self.journal),
        )
        await self.voice_loop.start()
        self.record("voice_activity_started", source="runtime")

    async def close_voice_activity(self) -> None:
        if self.voice_loop is not None:
            await close_safely(self.voice_loop.close, source="browser", faults=self.faults)
            self.record(
                "voice_activity_stopped",
                source="runtime",
                polls=self.voice_loop.polls,
                poll_failures=self.voice_loop.poll_failures,
                last_poll_error=self.voice_loop.last_poll_error,
            )
            self.voice_loop = None

    async def start_capture_drain(self, *, enabled: bool = False) -> None:
        if not enabled or self.capture_drain is not None:
            return
        if isinstance(self.audio, SupportsCaptureRegistry):
            self.capture_registry = self.audio.capture_registry
        else:
            self.capture_registry = StreamRegistry()
        self.capture_drain = CaptureDrainLoop(
            self.page,
            self.capture_registry,
            polling=DrainPolling(
                max_consecutive_failures=self.config.audio.drain_max_consecutive_failures,
                failure_journal_every=self.config.audio.drain_failure_journal_every,
            ),
            sinks=ConsumerSink(faults=self.faults, journal=self.journal),
            twin_name=meet_display_name(self.config.twin_name),
        )
        await self.capture_drain.start()
        self.record("stream_capture_started", source="runtime")

    async def close_capture_drain(self) -> None:
        if self.capture_drain is not None:
            await close_safely(self.capture_drain.close, source="browser", faults=self.faults)
            self.capture_drain = None
        self.capture_registry = None

    def watch_perception_sync(self) -> None:
        if self.perception is None or self.perception_sync_watched:
            return
        self.page.on("response", self.perception.sensors.on_response)
        self.perception_sync_watched = True

    def watch_meeting_events(self) -> None:
        perception = self.perception
        if perception is None or self._events_watched:
            return
        perception.timeline.subscribe(self._on_timeline_event)
        self._events_watched = True

    def _on_timeline_event(self, event: TimelineEvent) -> None:
        if isinstance(event, ChatReceived):
            self._on_chat_line(event.line)
        elif isinstance(event, ScreenShown | ScreenRead):
            self._on_screen(event.segment)

    def _on_screen(self, segment: ScreenSegment) -> None:
        perception = self.perception
        if perception is None:
            return
        if segment.ref != perception.timeline.snapshot().current_ref:
            return
        if self.kernel is not None:
            self.kernel.screen(segment)
        if self.moments is not None and segment.reading is not None:
            reading = segment.reading
            points = reading.key_points if reading.is_meeting_content else []
            text = "; ".join(part for part in (reading.title, *points[:2]) if part)
            if text:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                task = loop.create_task(
                    self._observe_screen_moment(segment.ref, text),
                    name=f"screen-moment-{segment.ref}",
                )
                self.moment_tasks.add(task)
                task.add_done_callback(self.moment_tasks.discard)

    async def _observe_screen_moment(self, ref: str, text: str) -> None:
        if self.moments is not None:
            await self.moments.observe_screen(ref=ref, text=text, now=self.monotonic())

    def _on_chat_line(self, line: ChatLine) -> None:
        heard = None if line.own or line.backlog else _chat_event(line)
        if heard is not None and self.conversation is not None:
            self.record(
                "chat_line_observed",
                source="perception",
                ref=line.ref,
                chars=len(line.text),
            )
        if self.kernel is not None:
            self.kernel.chat(
                ChatObserved(
                    message_id=line.ref,
                    device_id=line.sender.participant_id,
                    text=line.text,
                    own=line.own,
                    backlog=line.backlog,
                ),
                heard=heard,
            )

    def watch_roster_keywords(self) -> None:
        perception = self.perception
        if perception is None:
            return
        if self._roster_watched:
            return
        sensors = perception.sensors
        shared = self._shared_roster_listener = sensors.roster_listener

        def listener(roster: MeetRoster) -> None:
            if shared is not None:
                shared(roster)
            self.bias_transcriber(roster)

        sensors.roster_listener = listener
        self._roster_watched = True

    def bias_transcriber(self, roster: MeetRoster) -> None:
        audio = self.audio
        if audio is None or not isinstance(audio, SupportsKeywords):
            return
        names = [name for name in roster.people().values() if name]
        if audio.update_keywords(names):
            self.record("stt_keywords_recorded", source="audio", keywords=len(names))

    async def start_perception(self) -> None:
        if self.perception is None or self.perception_drain is not None:
            return
        self.watch_perception_sync()
        self.watch_roster_keywords()
        self.watch_meeting_events()
        drain = PerceptionDrain(
            self.page,
            self.perception.sensors,
            schedule=replace(DEFAULT_PERCEPTION_SCHEDULE, monotonic=self.monotonic),
            sinks=ConsumerSink(faults=self.faults, journal=self.journal),
        )
        self.perception_drain = drain
        await drain.start()
        self.record("perception_drain_started", source="runtime")

    async def close_perception(self) -> None:
        drain = self.perception_drain
        if drain is not None:
            self.perception_drain = None
            await close_safely(drain.close, source="browser", faults=self.faults)
            self.record(
                "perception_drain_stopped",
                source="runtime",
                polls=drain.polls,
                poll_failures=drain.poll_failures,
                last_poll_error=drain.last_poll_error,
                frames=drain.sensors.frames_seen,
                rejected=drain.sensors.rejected_messages,
            )
        perception = self.perception
        if perception is None:
            return
        if self.perception_sync_watched:
            self.page.remove_listener("response", perception.sensors.on_response)
            self.perception_sync_watched = False
        if self._events_watched:
            perception.timeline.unsubscribe(self._on_timeline_event)
            self._events_watched = False
        if self._roster_watched:
            perception.sensors.roster_listener = self._shared_roster_listener
            self._roster_watched = False

    async def _start_guarded(self, starter: Callable[[], Awaitable[None]], operation: str) -> None:
        try:
            await starter()
        except RuntimeError as error:
            if self.faults is not None:
                self.faults.record(classify_exception("browser", error, operation=operation))

    async def run_monitor(self, admitted_at: float) -> str:
        try:
            await self._start_guarded(self.start_participant_observer, "participant_observer")
            await self._start_capture_guarded(enabled=self.config.conversation.per_stream_enabled)
            await self._start_guarded(self.start_voice_activity, "voice_activity")
            await self._start_guarded(self.start_perception, "perception_drain")
            return await self._monitor_loop(admitted_at)
        finally:
            await self.close_perception()
            await self.close_voice_activity()
            await self.close_capture_drain()
            await self.close_participant_observer()

    async def _poll_stop(self, deadline: float) -> str | None:
        if self.commands is not None and self.commands.left:
            return await self.finish("leave_requested", "policy", "twin left the call on request")
        if self.stop.is_set():
            return await self.finish("owner_stopped", "owner_action", "owner requested stop")
        if self.monotonic() >= deadline:
            return await self.finish("duration_reached", "policy", "session duration reached")
        return None

    async def _service_conversation(self) -> None:
        if self.conversation is not None:
            try:
                self.conversation.raise_if_failed()
            except ConversationError as error:
                await self.disable_conversation(error)

    async def _service_audio(self, remote_participants: int | None) -> None:
        if self.capture_drain is not None:
            self.capture_drain.raise_if_failed()
        if self.audio is None:
            return
        self.audio.raise_if_failed()
        if not isinstance(self.audio, SupportsMaintenance):
            return
        await until_stopped(
            self.audio.maintenance_tick(
                is_busy=self.conversation is not None and self.conversation.is_busy,
                remote_participants=remote_participants,
            ),
            self.stop,
        )

    async def check_presence(self, scan: MonitorScan) -> tuple[int | None, str | None]:
        now = self.monotonic()
        dom = (
            scan.remote_participants
            if now - scan.presence_at <= DOM_PRESENCE_FRESH_SECONDS
            else None
        )
        perception = self.perception
        sensors = perception.sensors if perception is not None else None
        if self.kernel is not None:
            self.kernel.dom_remote(dom)
            self.kernel.protocol_health(available=self._protocol_available())
        was_drifting = self.presence.drifting
        reading = self.presence.observe(
            now,
            state=sensors.roster.state() if sensors is not None else None,
            heartbeats=sensors.heartbeats if sensors is not None else 0,
            dom_remote=dom,
        )
        if reading.drift and not was_drifting:
            self.record(
                "presence_drift_observed",
                source="runtime",
                protocol=sensors.roster.state().remote_count if sensors is not None else None,
                dom=dom,
            )
        if not self.presence.due(now):
            return reading.remote, None
        finished = await self.finish(
            "participants_left",
            "policy",
            f"No remote participants for the presence window ({reading.source})",
        )
        return reading.remote, finished

    def _note_slow_poll(self, poll_seconds: float) -> None:
        if poll_seconds >= 1.0 and self.journal is not None:
            self.journal.record("monitor_polled", source="runtime", duration_ms=poll_seconds * 1000)

    def protocol_call_state(self) -> CallObservation | None:
        perception = self.perception
        sensors = perception.sensors if perception is not None else None
        if sensors is None or not sensors.drained_within(DRAIN_STALE_SECONDS):
            return None
        return protocol_call_state(sensors.roster.own_user(), sensors.peer_states)

    def protocol_admitted(self) -> bool:
        perception = self.perception
        sensors = perception.sensors if perception is not None else None
        if sensors is None or not sensors.synced_within(DRAIN_STALE_SECONDS):
            return False
        own = sensors.roster.own_user()
        return own is not None and own.present

    async def observe_call(self, page: Page, signals: MeetSignals) -> CallObservation:
        protocol = self.protocol_call_state()
        if protocol is not None and protocol.state == "in_call":
            return protocol
        dom = await observe_call_state(page, signals)
        if protocol is not None and dom.headings != self.end_screen:
            self.end_screen = dom.headings
            self.record(
                "call_end_screen_observed",
                source="browser",
                headings=dom.headings,
                page_state=dom.state,
                detail=protocol.detail,
            )
        return merge_call_state(protocol, dom)

    def _protocol_available(self) -> bool:
        perception = self.perception
        sensors = perception.sensors if perception is not None else None
        if sensors is None or sensors.heartbeats == 0:
            return False
        heartbeat = self.presence.last_heartbeat
        if heartbeat is None:
            return False
        return self.monotonic() - heartbeat <= PROTOCOL_STALE_SECONDS

    async def track_observation(self, scan: MonitorScan, checked: WatchdogCheck) -> str | None:
        if not checked.observation_failed:
            scan.failing_since = None
            scan.hard_failures = 0
            return None
        cause = next(
            (event.detail for event in checked.events if event.kind == "watchdog_failed"),
            "unknown",
        )
        now = self.monotonic()
        if scan.failing_since is None:
            scan.failing_since = now
        if cause != "TimeoutError":
            scan.hard_failures += 1
        failing_seconds = now - scan.failing_since
        if scan.hard_failures < 2 and failing_seconds < OBSERVATION_GRACE_SECONDS:
            return None
        self.record(
            "ui_observation_expired",
            source="browser",
            failing_ms=round(failing_seconds * 1000),
            detail=cause,
        )
        if self._protocol_available():
            return None
        return await self.finish(
            "browser_failed",
            "system_fault",
            f"Meeting UI observation failed for {failing_seconds:.0f}s: {cause}",
        )

    async def _record_scan_events(
        self, scan: MonitorScan, checked: WatchdogCheck, now: float
    ) -> str | None:
        scan.next_scan = (
            now + checked.next_check_seconds * self.config.meeting.monitor_poll_seconds / 5
        )
        scan.remote_participants = (
            max(0, checked.participant_count - 1) if checked.participant_count is not None else None
        )
        scan.presence_at = self.monotonic()
        for event in checked.events:
            self.record(
                event.kind,
                source="browser",
                fingerprint=event.fingerprint,
                detail=event.detail,
                ttl_ms=None if event.ttl_seconds is None else event.ttl_seconds * 1000,
            )
            if event.kind == "manual_action_expired":
                return await self.finish(
                    "browser_failed", "system_fault", "Meeting UI needs manual intervention"
                )
        return None

    async def apply_observation(self, checked: WatchdogCheck) -> str | None:
        observation = checked.observation
        if self.kernel is not None and observation.state != "unknown":
            returning = self.disconnected_from is not None or self.fresh_browser
            joined = observation.state == "in_call"
            self.kernel.call_state(observation.state, new_epoch=joined and returning)
            if joined:
                self.fresh_browser = False
        if observation.state in ("removed", "ended"):
            kind: LifecycleEventKind = (
                "removed" if observation.state == "removed" else "meeting_ended"
            )
            self._send(kind, "host_action", observation.detail)
            return observation.detail
        phase = self.phase_now()
        if observation.state == "lobby" and phase in _LIVE_PHASES:
            self.disconnected_from = phase
            self._send("connection_lost", "system_fault", observation.detail)
            if self.conversation is not None:
                await self.conversation.pause()
        elif (
            observation.state == "in_call"
            and phase == "joining"
            and self.disconnected_from is not None
        ):
            self._send("reconnected", "system_fault", observation.detail)
            self.disconnected_from = None
            if self.conversation is not None:
                self.conversation.resume()
        return None

    async def _scan_once(
        self, watchdog: UIWatchdog, scan: MonitorScan, now: float
    ) -> tuple[str | None, bool]:
        poll_started = self.monotonic()
        checked = await until_stopped(watchdog.check(), self.stop)
        if checked is None:
            return None, True
        self._note_slow_poll(self.monotonic() - poll_started)
        finished = await self._record_scan_events(scan, checked, now)
        if finished is not None:
            return finished, False
        finished = await self.track_observation(scan, checked)
        if finished is not None:
            return finished, False
        return await self.apply_observation(checked), False

    async def _monitor_loop(self, admitted_at: float) -> str:
        clock_start = admitted_at
        if self.config.resume and self.join_started is not None:
            clock_start = self.join_started
        deadline = clock_start + self.config.meeting.session_duration_seconds
        watchdog = UIWatchdog(
            self.page, signals=self.signals, observe=self.observe_call, monotonic=self.monotonic
        )
        scan = MonitorScan(
            next_scan=admitted_at,
            remote_participants=None,
            presence_at=admitted_at,
        )
        while True:
            finished = await self._poll_stop(deadline)
            if finished is not None:
                return finished
            if self.browser_lost():
                return await self.finish("browser_failed", "system_fault", "the browser was lost")
            await self._service_conversation()
            remote, finished = await self.check_presence(scan)
            if finished is not None:
                return finished
            await self._service_audio(remote)
            now = self.monotonic()
            if now >= scan.next_scan:
                finished, recheck = await self._scan_once(watchdog, scan, now)
                if finished is not None:
                    return finished
                if recheck:
                    continue
            await self.wait(
                min(1.0, scan.next_scan - self.monotonic(), deadline - self.monotonic())
            )

    async def disable_conversation(self, error: ConversationError) -> None:
        if self.faults is not None and error.__cause__ is None:
            self.faults.record(classify_exception("agent", error))
        if self.conversation is not None:
            await close_safely(self.conversation.close, source="agent", faults=self.faults)
            self.conversation = None
        self.record(
            "conversation_disabled",
            source="runtime",
            detail="Listening continues without agent replies",
        )

    def record(self, event: str, **fields: Any) -> None:
        if self.journal is not None:
            self.journal.record(event, **fields)

    async def wait(self, seconds: float) -> None:
        async def delay() -> None:
            await self.sleep(max(0, seconds))

        await until_stopped(delay(), self.stop)

    async def finish(
        self, kind: LifecycleEventKind, attribution: LifecycleAttribution, detail: str
    ) -> str:
        self.origin_kind = kind
        self.origin_attribution = attribution
        self._send(kind, attribution, detail)
        await self.close_perception()
        await self.close_participant_observer()
        if kind == "browser_failed":
            await self.detach_media()
        else:
            await self.end_media()
        return detail

    async def detach_media(self) -> None:
        if self.conversation is not None:
            await close_safely(self.conversation.pause, source="agent", faults=self.faults)
        if self.audio is not None:
            await close_safely(self.audio.stop_playback, source="audio", faults=self.faults)

    async def end_media(self) -> None:
        if self.conversation is not None:
            await close_safely(self.conversation.close, source="agent", faults=self.faults)
        if self.audio is not None:
            await close_safely(self.audio.stop, source="audio", faults=self.faults)


@dataclass(slots=True)
class SessionWiring:
    stop: asyncio.Event | None = None
    signals: MeetSignals = DEFAULT_MEET_SIGNALS
    open_page: Callable[..., AbstractAsyncContextManager[Page]] = open_direct_page
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    monotonic: Callable[[], float] = time.monotonic
    open_audio: Callable[[], AbstractAsyncContextManager[MeetingAudio]] | None = None
    initial_speech: str | None = None
    conversation: MeetingConversation | None = None
    faults: FaultReporter | None = None
    journal: Journal | None = None
    preflight: Callable[[], Coroutine[Any, Any, list[ProbeResult]]] | None = None
    preflight_hosts: tuple[str, ...] | None = None
    preflight_budget_seconds: float | None = None
    voice_activity: VoiceActivityTracker | None = None
    commands: CommandRunner | None = None
    perception: PerceptionStack | None = None
    on_phase: Callable[[PublicPhase], None] | None = None
    moments: MomentDetector | None = None
    kernel: KernelPort | None = None


_PreflightFactory = Callable[[], Coroutine[Any, Any, list[ProbeResult]]]


def _validate_session_audio(hooks: SessionWiring) -> None:
    if hooks.initial_speech is not None and hooks.open_audio is None:
        raise ValueError("initial speech requires meeting audio")
    if hooks.conversation is not None and hooks.open_audio is None:
        raise ValueError("conversation requires meeting audio")


def _resolve_journal(hooks: SessionWiring, config: SessionConfig) -> Journal:
    if hooks.journal is not None:
        return hooks.journal
    if hooks.faults is not None:
        return hooks.faults.journal
    return Journal(config.meeting_id)


def _resolve_preflight(
    preflight: _PreflightFactory | None, hosts: tuple[str, ...] | None, budget: float
) -> _PreflightFactory | None:
    if preflight is None and hosts is not None:
        resolved_hosts = hosts

        async def from_hosts(hosts: tuple[str, ...] = resolved_hosts) -> list[ProbeResult]:
            return await run_preflight(hosts, budget_seconds=budget)

        return from_hosts
    return preflight


async def _collect_preflight_probes(
    preflight: _PreflightFactory,
    budget: float,
    stop_event: asyncio.Event,
    faults: FaultReporter | None,
) -> list[ProbeResult] | None:
    try:
        async with asyncio.timeout(budget):
            return await until_stopped(preflight(), stop_event)
    except (OSError, TimeoutError) as error:
        if faults is not None:
            faults.record(classify_exception("preflight", error))
        return []


async def _report_preflight_failure(
    lifecycle: SessionLifecycle,
    faults: FaultReporter | None,
    probes: list[ProbeResult],
) -> str:
    failed_hosts = ", ".join(probe.host for probe in probes if not probe.ok)
    detail = f"preflight_unreachable: {failed_hosts or 'probe failed'}"
    if faults is not None:
        faults.record(ProviderFault("preflight", "unavailable", retryable=True))
    lifecycle.send("infra_failed", "system_fault")
    return detail


async def _run_preflight_phase(
    lifecycle: SessionLifecycle,
    stop_event: asyncio.Event,
    faults: FaultReporter | None,
    preflight: _PreflightFactory | None,
    budget: float,
) -> str | None:
    if preflight is None:
        return None
    probes = await _collect_preflight_probes(preflight, budget, stop_event, faults)
    if probes is None or stop_event.is_set():
        lifecycle.send("owner_stopped", "owner_action")
        return "Owner stopped preflight"
    if not probes or not all(probe.ok for probe in probes):
        return await _report_preflight_failure(lifecycle, faults, probes)
    return None


async def _open_session_page(
    resources: TeardownStack,
    config: SessionConfig,
    open_page: Callable[..., AbstractAsyncContextManager[Page]],
    open_audio: Callable[[], AbstractAsyncContextManager[MeetingAudio]] | None,
    stop_event: asyncio.Event,
) -> Page | None:
    return await until_stopped(
        resources.enter_async_context(
            open_page(
                launch=BrowserLaunch(
                    headless=config.browser.headless,
                    license_key=(
                        config.browser.license_key.get_secret_value()
                        if config.browser.license_key
                        else None
                    ),
                    fingerprint_seed=stable_fingerprint_seed(config.twin_id),
                    profile_dir=config.browser_profile_dir,
                    warmup=config.browser.warmup,
                    timezone=config.browser.timezone,
                ),
                **(
                    {
                        "environment": {
                            "PULSE_SOURCE": AGENT_MIC_SOURCE_NAME,
                            "PULSE_SINK": MEETING_SINK_NAME,
                        }
                    }
                    if open_audio is not None
                    else {}
                ),
            )
        ),
        stop_event,
    )


async def _open_session_audio(
    session: TeardownStack,
    hooks: SessionWiring,
    stop_event: asyncio.Event,
    lifecycle: SessionLifecycle,
    journal: Journal,
) -> tuple[MeetingAudio | None, str | None]:
    if hooks.open_audio is None:
        return None, None
    try:
        audio = await until_stopped(session.enter_async_context(hooks.open_audio()), stop_event)
    except MeetingAudioError as error:
        lifecycle.send("infra_failed", "system_fault")
        return None, f"meeting audio could not start: {_failure_detail(error)}"
    if audio is None:
        lifecycle.send("owner_stopped", "owner_action")
        return None, "owner stopped audio startup"
    if hooks.conversation is not None:
        session.push_async_callback(hooks.conversation.close)
    journal.record("audio_opened", source="runtime")
    return audio, None


@dataclass(slots=True)
class _BrowserLoss:
    lifecycle: SessionLifecycle
    phase: PublicPhase | None = None

    def mark(self, *_: object) -> None:
        if self.phase is None:
            self.phase = self.lifecycle.phase

    @property
    def rejoinable(self) -> bool:
        return self.phase is not None and self.phase not in ("leaving", "ended")


@dataclass(slots=True)
class _Drive:
    config: SessionConfig
    hooks: SessionWiring
    stop_event: asyncio.Event
    lifecycle: SessionLifecycle
    journal: Journal
    rejoins: list[float] = field(default_factory=list)
    audio: MeetingAudio | None = None
    loss: _BrowserLoss | None = None
    greeting: str | None = None
    detail: str = ""

    @property
    def crashed(self) -> bool:
        return (
            self.loss is not None
            and self.loss.rejoinable
            and self.lifecycle.state["terminal_reason"] == "browser_failure"
        )

    @property
    def blocked_rejoin(self) -> bool:
        blocked = self.lifecycle.state["terminal_reason"] == "blocked_by_platform"
        return blocked and bool(self.rejoins)


async def _launch_session_browser(drive: _Drive, epoch: TeardownStack) -> str:
    config, hooks, stop_event, lifecycle = (
        drive.config,
        drive.hooks,
        drive.stop_event,
        drive.lifecycle,
    )
    page = await _open_session_page(epoch, config, hooks.open_page, hooks.open_audio, stop_event)
    if page is None:
        detail = "owner stopped browser startup"
        lifecycle.send("owner_stopped", "owner_action")
        return detail
    if hooks.perception is not None:
        hooks.perception.sensors.begin_epoch()
    loss = drive.loss = _BrowserLoss(lifecycle)

    def lost(*_: object) -> None:
        loss.mark()

    page.on("crash", lost)
    page.on("close", lost)
    if hooks.commands is not None and config.meet_actions_enabled:
        hooks.commands.bind_page(
            page, sleep=hooks.sleep, monotonic=hooks.monotonic, stop=stop_event
        )
    worker = MeetingWorker(
        config,
        page,
        stop_event,
        hooks.signals,
        hooks.sleep,
        hooks.monotonic,
        hooks.open_audio,
        drive.greeting,
        hooks.conversation,
        audio=drive.audio,
        faults=hooks.faults,
        journal=drive.journal,
        voice_activity=hooks.voice_activity,
        perception=hooks.perception,
        on_phase=hooks.on_phase,
        moments=hooks.moments,
        kernel=hooks.kernel,
        commands=hooks.commands,
        fresh_browser=bool(drive.rejoins),
        browser_lost=lambda: loss.phase is not None,
    )
    try:
        await run_lifecycle(
            lifecycle,
            worker,
            retry=JoinRetry(
                max_attempts=config.meeting.join_max_attempts,
                base_seconds=config.meeting.join_retry_base_seconds,
                cap_seconds=config.meeting.join_retry_cap_seconds,
            ),
            sleep=hooks.sleep,
        )
    finally:
        if page.is_closed():
            loss.mark()
        page.remove_listener("crash", lost)
        page.remove_listener("close", lost)
        drive.greeting = worker.initial_speech
        if hooks.commands is not None:
            await hooks.commands.release_page()
        if loss.rejoinable or drive.blocked_rejoin:
            await worker.detach_media()
        else:
            await worker.end_media()
    return worker.detail or "session ended"


async def _prepare_session(
    config: SessionConfig,
    hooks: SessionWiring,
    stop_event: asyncio.Event,
    lifecycle: SessionLifecycle,
) -> str | None:
    if stop_event.is_set():
        lifecycle.send("owner_stopped", "owner_action")
        return "owner requested stop before startup"
    budget = (
        hooks.preflight_budget_seconds
        if hooks.preflight_budget_seconds is not None
        else config.preflight.budget_seconds
    )
    preflight = _resolve_preflight(hooks.preflight, hooks.preflight_hosts, budget)
    ended = await _run_preflight_phase(lifecycle, stop_event, hooks.faults, preflight, budget)
    if ended is None and lifecycle.terminal:
        return "session already ended"
    return ended


async def _record_conversation_failure(
    lifecycle: SessionLifecycle, journal: Journal, error: ConversationError
) -> str:
    detail = f"conversation failed ({type(error).__name__})"
    journal.record(
        "conversation_error_recorded",
        source="runtime",
        error_type=type(error).__name__,
        traceback=bounded_traceback(error),
    )
    lifecycle.send("conversation_failed", "system_fault")
    return detail


async def _record_browser_failure(
    lifecycle: SessionLifecycle, journal: Journal, error: Exception
) -> str:
    detail = f"browser session failed ({type(error).__name__})"
    journal.record(
        "browser_error_recorded",
        source="runtime",
        error_type=type(error).__name__,
        traceback=bounded_traceback(error),
    )
    lifecycle.send("browser_failed", "system_fault")
    return detail


async def drive_session(
    config: SessionConfig,
    hooks: SessionWiring,
    stop_event: asyncio.Event,
    session: TeardownStack,
    lifecycle: SessionLifecycle,
) -> str:
    journal = _resolve_journal(hooks, config)
    if lifecycle.terminal:
        return "session already ended"
    drive = _Drive(config, hooks, stop_event, lifecycle, journal, greeting=hooks.initial_speech)
    ended, error = await _guarded(drive, lambda: _start_session(drive, session))
    if error is not None:
        return await _settle_failure(drive, error)
    if ended is not None:
        return ended
    while True:
        detail = await _drive_once(drive)
        if detail != REJOIN:
            return detail
        if not _may_rejoin(drive.rejoins, hooks.monotonic()):
            return drive.detail
        blocked = drive.blocked_rejoin
        lifecycle.reset(initial_lifecycle_state(config.owner_id, config.twin_id, config.meeting_id))
        if hooks.kernel is not None:
            hooks.kernel.call_state("lobby")
        delay = BLOCKED_REJOIN_SECONDS if blocked else rejoin_delay(len(drive.rejoins))
        await _guarded(drive, partial(until_stopped, _pause(hooks.sleep, delay), stop_event))
        if stop_event.is_set():
            lifecycle.send("owner_stopped", "owner_action")
            return "owner stopped the rejoin"
        journal.record(
            "browser_rejoined",
            source="runtime",
            attempt=len(drive.rejoins),
            waited_ms=round(delay * 1000),
            detail=(
                "Meet blocked the rejoin and the twin knocks again"
                if blocked
                else "the browser crashed and the twin joins again"
            ),
        )


def rejoin_delay(attempt: int) -> float:
    return min(REJOIN_DELAY_CAP_SECONDS, REJOIN_DELAY_SECONDS * 2.0 ** (attempt - 1))


async def _pause(sleep: Callable[[float], Awaitable[None]], seconds: float) -> None:
    await sleep(seconds)


def _may_rejoin(rejoins: list[float], now: float) -> bool:
    while rejoins and now - rejoins[0] > REJOIN_WINDOW_SECONDS:
        rejoins.pop(0)
    return len(rejoins) <= REJOIN_LIMIT


async def _start_session(drive: _Drive, session: TeardownStack) -> str | None:
    if drive.hooks.commands is not None:
        session.push_async_callback(drive.hooks.commands.close)
    if drive.hooks.perception is not None:
        session.push_async_callback(drive.hooks.perception.close)
    ended = await _prepare_session(drive.config, drive.hooks, drive.stop_event, drive.lifecycle)
    if ended is not None:
        return ended
    drive.audio, ended = await _open_session_audio(
        session, drive.hooks, drive.stop_event, drive.lifecycle, drive.journal
    )
    return ended


async def _guarded[T](
    drive: _Drive, call: Callable[[], Awaitable[T]]
) -> tuple[T | None, Exception | None]:
    try:
        return await capture_error(call)
    except asyncio.CancelledError:
        drive.lifecycle.send("cancelled", "owner_action")
        raise


async def _settle_failure(drive: _Drive, error: Exception) -> str:
    lifecycle, journal = drive.lifecycle, drive.journal
    if isinstance(error, FakeYouError):
        raise error
    if drive.stop_event.is_set() and lifecycle.phase not in ("leaving", "ended"):
        journal.record(
            "browser_error_recorded",
            source="runtime",
            error_type=type(error).__name__,
            detail="during owner-requested teardown",
        )
        lifecycle.send("owner_stopped", "owner_action")
        return "owner requested stop"
    if isinstance(error, ConversationError):
        return await _record_conversation_failure(lifecycle, journal, error)
    return await _record_browser_failure(lifecycle, journal, error)


async def _drive_once(drive: _Drive) -> str:
    async def attempt() -> str:
        async with session_resources(drive.hooks.faults) as epoch:
            return await _launch_session_browser(drive, epoch)

    drive.loss = None
    outcome, error = await _guarded(drive, attempt)
    detail = await _settle_failure(drive, error) if error is not None else outcome
    assert detail is not None
    if drive.crashed or drive.blocked_rejoin:
        drive.rejoins.append(drive.hooks.monotonic())
        drive.detail = detail
        return REJOIN
    return detail


async def run_meeting_session(
    config: SessionConfig, wiring: SessionWiring | None = None
) -> SessionResult:
    hooks = wiring if wiring is not None else SessionWiring()
    _validate_session_audio(hooks)
    stop_event = hooks.stop if hooks.stop is not None else asyncio.Event()
    async with session_resources(hooks.faults) as session:
        lifecycle = SessionLifecycle(
            initial_lifecycle_state(config.owner_id, config.twin_id, config.meeting_id)
        )
        detail = await drive_session(config, hooks, stop_event, session, lifecycle)
        final = lifecycle.state
    return _terminal_result(
        final["phase"],
        cast(TerminalReason | None, final["terminal_reason"]),
        detail,
        hooks.faults,
    )
