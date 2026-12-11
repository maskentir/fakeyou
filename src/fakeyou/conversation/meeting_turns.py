from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from fakeyou.config.settings import DEFAULTS
from fakeyou.conversation.actor import (
    ActorWiring,
    DeferredOptions,
    FloorActor,
    IngressOptions,
    IngressTiming,
    PolicyOptions,
    ReplyOptions,
    TransitionObserver,
    addressing_phrases,
    reply_mode,
)
from fakeyou.conversation.control import ReplyControl
from fakeyou.conversation.conversation import (
    ConversationResponder,
    StreamingConversationResponder,
)
from fakeyou.conversation.meeting_messages import MeetingHistory, NoHistory
from fakeyou.conversation.model_responder import ReplierStreamResponder, ReplierWholeResponder
from fakeyou.conversation.moments import MomentDetector
from fakeyou.conversation.participation_graph import JudgeThresholds, TurnJudging
from fakeyou.conversation.reply_draft import HeldEffects
from fakeyou.conversation.reply_planner import TurnLanguage
from fakeyou.conversation.session import MeetingAudio
from fakeyou.conversation.thinking_cue import thinking_cue_for
from fakeyou.conversation.turn_graph import (
    CommandPort,
    EvidencePort,
    Responder,
    SentenceLimits,
    StateSpeech,
    StreamTurnFactory,
    ToolStartHook,
    TurnPlanning,
    WholeResponder,
    WholeTurnFactory,
    build_turn_graph,
)
from fakeyou.conversation.turn_judge import JudgeCache, TurnJudge, WindowSource
from fakeyou.conversation.turn_recovery import RecoveryOptions
from fakeyou.foundation.clock import monotonic
from fakeyou.foundation.participation import ParticipationLevel
from fakeyou.foundation.taxonomy import Subsystem
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.foundation.triggers import ReplyChannel
from fakeyou.observability.diagnostics import DEFAULT_DIAGNOSTICS, Diagnostics
from fakeyou.session.identity import PresenceFact

MeetingReplier = ConversationResponder | StreamingConversationResponder


@dataclass(frozen=True, slots=True)
class TurnInteraction:
    on_transition: TransitionObserver | None = None
    wake_phrases: Sequence[str] = ()
    twin_names: Sequence[str] = ()
    owner_names: Sequence[str] = ()
    barge_in: bool = False
    barge_in_judge_enabled: bool = True
    apologize: bool = True
    participant_policy_enabled: bool = False
    participation_level: ParticipationLevel = "contributor"
    others_speaking: Callable[[], bool] | None = None
    presence: Callable[[], PresenceFact] | None = None
    judge: TurnJudge | None = None
    history: MeetingHistory = NoHistory()
    judge_thresholds: JudgeThresholds = JudgeThresholds(
        reply=DEFAULTS.turn_judge.reply_threshold,
        clarify=DEFAULTS.turn_judge.clarify_threshold,
        barge_in=DEFAULTS.turn_judge.barge_in_threshold,
        unnamed_reply=DEFAULTS.turn_judge.unnamed_reply_threshold,
    )
    judge_window_lines: int = DEFAULTS.turn_judge.window_lines
    shadow: bool = False
    planning: TurnPlanning | None = None
    commands: CommandPort | None = None
    state_speech: StateSpeech | None = None
    evidence: EvidencePort | None = None
    control: ReplyControl | None = None


@dataclass(frozen=True, slots=True)
class TurnTiming:
    response_timeout_seconds: float = DEFAULTS.conversation.response_timeout_seconds
    quiet_gap_seconds: float = DEFAULTS.perception.attention.floor_gap_seconds
    deferred_ttl_seconds: float = DEFAULTS.perception.attention.ttl_seconds
    thinking_cue_after_seconds: float | None = None
    clock: Callable[[], float] = monotonic


@dataclass(frozen=True, slots=True)
class TurnGeneration:
    max_spoken_sentences: int = DEFAULTS.conversation.max_spoken_sentences
    language: str = DEFAULTS.speech.language
    sentence_streaming: bool = DEFAULTS.conversation.sentence_streaming
    speculative_replies: bool = DEFAULTS.conversation.speculative_replies
    speculative_interim_replies: bool = DEFAULTS.conversation.speculative_interim_replies
    fast_path_admission: bool = DEFAULTS.conversation.fast_path_admission
    turn_language: TurnLanguage | None = None


DEFAULT_TURN_INTERACTION = TurnInteraction()
DEFAULT_TURN_TIMING = TurnTiming()
DEFAULT_TURN_GENERATION = TurnGeneration()


@dataclass(frozen=True, slots=True)
class MeetingTurns:
    actor: FloorActor
    responder: MeetingReplier

    @property
    def is_busy(self) -> bool:
        return self.actor.is_busy

    def receive_chat(self, event: TranscriptEvent) -> bool:
        return self.actor.receive_chat(event)

    def receive_attention(self, event: TranscriptEvent, *, channel: ReplyChannel) -> bool:
        return self.actor.receive_attention(event, channel=channel)

    def bind_moments(self, detector: MomentDetector, *, max_interjections_per_10min: int) -> None:
        self.actor.bind_moments(detector, max_interjections_per_10min=max_interjections_per_10min)

    def bind(self, session: MeetingAudio) -> None:
        self.actor.bind(session)

    async def close(self) -> None:
        await self.actor.close()

    def raise_if_failed(self) -> None:
        self.actor.raise_if_failed()

    async def pause(self) -> None:
        await self.actor.pause()

    def resume(self) -> None:
        self.actor.resume()


class _SilentJournal:
    def record(self, event: str, *, source: Subsystem, **fields: Any) -> None:
        del event, source, fields


def _whole_turn(replier: ConversationResponder) -> WholeTurnFactory:
    def whole_turn(events: tuple[TranscriptEvent, ...], hook: ToolStartHook) -> WholeResponder:
        return ReplierWholeResponder(replier, events, hook)

    return whole_turn


def _stream_turn(replier: StreamingConversationResponder) -> StreamTurnFactory:
    def stream_turn(
        events: tuple[TranscriptEvent, ...],
        hook: ToolStartHook,
        request_id: str,
        *,
        effects: HeldEffects | None = None,
    ) -> Responder:
        return ReplierStreamResponder(replier.stream_sentences, events, hook, request_id, effects)

    return stream_turn


def _reply_options(replier: MeetingReplier, generation: TurnGeneration) -> ReplyOptions:
    streams = reply_mode(sentence_streaming=generation.sentence_streaming) == "streamed"
    if streams and isinstance(replier, StreamingConversationResponder):
        return ReplyOptions(stream_turn=_stream_turn(replier))
    if not isinstance(replier, ConversationResponder):
        raise TypeError("a stream-only responder cannot answer without sentence streaming")
    return ReplyOptions(
        whole_turn=_whole_turn(replier),
        sentences=SentenceLimits(
            max_sentences=generation.max_spoken_sentences, language=generation.language
        ),
    )


def _deferred_options(
    replier: MeetingReplier, interaction: TurnInteraction, timing: TurnTiming
) -> DeferredOptions:
    chat_turn = _whole_turn(replier) if isinstance(replier, ConversationResponder) else None
    return DeferredOptions(
        quiet_gap_seconds=timing.quiet_gap_seconds,
        ttl_seconds=timing.deferred_ttl_seconds,
        chat_turn=chat_turn,
        planning=interaction.planning,
        commands=interaction.commands,
        state_speech=interaction.state_speech,
        evidence=interaction.evidence,
        others_speaking=interaction.others_speaking,
    )


def _judging(interaction: TurnInteraction) -> TurnJudging | None:
    if interaction.judge is None:
        return None
    return TurnJudging(
        cache=JudgeCache(interaction.judge),
        windows=WindowSource(
            interaction.history,
            interaction.judge_window_lines,
            twin_names=tuple(dict.fromkeys((*interaction.wake_phrases, *interaction.twin_names))),
            owner_names=tuple(interaction.owner_names),
            presence=interaction.presence,
        ),
        thresholds=interaction.judge_thresholds,
    )


def build_meeting_turns(
    replier: MeetingReplier,
    *,
    interaction: TurnInteraction = DEFAULT_TURN_INTERACTION,
    timing: TurnTiming = DEFAULT_TURN_TIMING,
    generation: TurnGeneration = DEFAULT_TURN_GENERATION,
    diagnostics: Diagnostics = DEFAULT_DIAGNOSTICS,
) -> MeetingTurns:
    language = generation.turn_language
    reply = _reply_options(replier, generation)
    wake_phrases = addressing_phrases(interaction.wake_phrases)
    actor = FloorActor(
        build_turn_graph(),
        ActorWiring(
            journal=_SilentJournal() if diagnostics.journal is None else diagnostics.journal,
            judging=_judging(interaction),
            speculative_replies=generation.speculative_replies,
            speculative_interim_replies=generation.speculative_interim_replies,
            fast_path_admission=generation.fast_path_admission,
            clock=timing.clock,
            ingress=IngressOptions(
                addressing_names=addressing_phrases(
                    (*interaction.wake_phrases, *interaction.twin_names, *interaction.owner_names)
                ),
                wake_phrases=wake_phrases,
                timing=IngressTiming(clock=timing.clock),
                barge_in_judge_enabled=interaction.barge_in_judge_enabled,
                observer=interaction.participation_level == "observer",
            ),
        ),
    )
    actor.configure_control(interaction.control)
    actor.configure_recovery(
        RecoveryOptions(
            faults=diagnostics.faults,
            language=generation.language if language is None else language.read,
            response_timeout_seconds=timing.response_timeout_seconds,
            apologize=interaction.apologize,
        )
    )
    actor.configure_reply(reply)
    actor.configure_deferred(_deferred_options(replier, interaction, timing))
    actor.configure_barge_in(enabled=interaction.barge_in)
    actor.configure_shadow(enabled=interaction.shadow)
    actor.configure_cue(
        thinking_cue_for(
            generation.language,
            timing.thinking_cue_after_seconds,
            None if language is None else language.read,
        )
    )
    if interaction.on_transition is not None:
        actor.observe(interaction.on_transition)
    actor.configure_policy(
        PolicyOptions(
            enabled=interaction.participant_policy_enabled,
            others_speaking=interaction.others_speaking,
        )
    )
    actor.configure_participation_level(interaction.participation_level)
    return MeetingTurns(actor=actor, responder=replier)
