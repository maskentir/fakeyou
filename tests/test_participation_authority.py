import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fakeyou.config.settings import AttentionSettings
from fakeyou.conversation.actor import ActorWiring, FloorActor, IngressOptions
from fakeyou.conversation.conversation import MeetingResponder
from fakeyou.conversation.meeting_messages import NoHistory
from fakeyou.conversation.participation_graph import (
    JudgeThresholds,
    ParticipationRuntime,
    ParticipationState,
    participate,
)
from fakeyou.conversation.session import SessionConfig
from fakeyou.conversation.turn_graph import build_turn_graph
from fakeyou.conversation.turn_judge import JudgeCache, JudgeLine, JudgeWindow, TurnJudgement
from fakeyou.foundation.participation import ParticipationContext
from fakeyou.foundation.transcript import TranscriptEvent
from fakeyou.replay.harness import recorded_behavior
from tests._cli_support import TEST_OWNER_ID, TEST_TWIN_ID
from tests._conversation_support import event
from tests._persistence_fakes import RecordingJournal
from tests.test_participation import judgement as judged_claim
from tests.test_turn_graph_barge_in import FakeJournal, OneSentenceResponder, final_event


def _config(**changes: Any) -> SessionConfig:
    values: dict[str, Any] = {
        "owner_id": TEST_OWNER_ID,
        "twin_id": TEST_TWIN_ID,
        "meeting_id": "meeting-1",
        "link": "https://meet.google.com/abc-defg-hij",
        "twin_name": "Twin",
    }
    values.update(changes)
    return SessionConfig(**values)


def test_the_effective_level_derives_from_attention_when_unset() -> None:
    assert _config().effective_participation_level == "addressed"
    assert (
        _config(attention=AttentionSettings(enabled=True)).effective_participation_level
        == "contributor"
    )


def test_an_explicit_level_wins_over_the_attention_derivation() -> None:
    enabled = AttentionSettings(enabled=True)

    assert (
        _config(attention=enabled, participation_level="observer").effective_participation_level
        == "observer"
    )
    assert (
        _config(attention=enabled, participation_level="addressed").effective_participation_level
        == "addressed"
    )
    assert _config(participation_level="owner-voice").effective_participation_level == "owner-voice"


def test_recorded_behavior_reads_the_level_from_the_session_file(tmp_path: Path) -> None:
    path = tmp_path / "session.json"
    path.write_text(json.dumps({"participation_level": "owner-voice"}))

    assert recorded_behavior(path).participation_level == "owner-voice"

    path.write_text(json.dumps({"participation_level": "nonsense"}))
    assert recorded_behavior(path).participation_level is None


class _PlainAgent:
    def __init__(self) -> None:
        self.calls = 0

    async def ainvoke(self, payload: Any, config: Any = None, **kwargs: Any) -> dict[str, Any]:
        del payload, config, kwargs
        from langchain_core.messages import AIMessage

        self.calls += 1
        return {"messages": [AIMessage(content="I am here.")]}


def _attention_event() -> TranscriptEvent:
    from fakeyou.foundation.transcript import AttentionContext

    return TranscriptEvent(
        id="a1",
        timestamp=datetime.now(UTC).isoformat(),
        source="meeting_attention",
        text="The screen changed.",
        finalized=True,
        participant_id="unknown",
        speaker_evidence_id=None,
        attention=AttentionContext(
            kind="screen",
            trigger_text="Launch Timeline changed",
            trigger_event_id="screen#1",
        ),
    )


async def test_an_addressed_level_blocks_attention_without_calling_the_agent() -> None:
    agent = _PlainAgent()
    journal = RecordingJournal()
    responder = MeetingResponder(
        cast(Any, agent), NoHistory(), journal=journal, participation_level="addressed"
    )

    chunk = await responder.respond([_attention_event()], lambda: None)

    assert chunk.text == ""
    assert agent.calls == 0
    blocked = journal.events("speech_blocked")
    assert len(blocked) == 1
    assert blocked[0]["authority_level"] == "addressed"


async def test_a_contributor_gated_turn_speaks_through_the_regular_agent() -> None:
    from fakeyou.conversation.contribution import OwnerModelSource, source_registry
    from fakeyou.conversation.speech_book import BookSource
    from tests._conversation_support import claim, plan_reply
    from tests.test_critic import _Agent, _Critic, _verdict

    journal = RecordingJournal()
    critic = _Critic(_verdict())
    plan = plan_reply(claim("The launch is on 14 October.", "om-beta", speaks_as="twin"))
    responder = MeetingResponder(
        cast(Any, _Agent(plan)),
        NoHistory(),
        journal=journal,
        book_source=BookSource(
            registry=source_registry(
                owner_model={
                    "om-beta": OwnerModelSource(
                        "The Orchid beta launch is planned for 14 October 2026",
                        "room_speakable",
                    )
                }
            )
        ),
        critic=cast(Any, critic),
        participation_level="contributor",
    )

    chunk = await responder.respond([_attention_event()], lambda: None)

    assert chunk.text == "The launch is on 14 October."
    assert len(critic.calls) == 1
    assert journal.events("contribution_verified")[0]["authority_level"] == "contributor"


async def test_a_contributor_level_blocks_an_owner_view_before_the_critic() -> None:
    from fakeyou.conversation.contribution import OwnerModelSource, source_registry
    from fakeyou.conversation.speech_book import BookSource
    from tests._conversation_support import claim, plan_reply
    from tests.test_critic import _Agent, _Critic, _verdict

    journal = RecordingJournal()
    critic = _Critic(_verdict())
    plan = plan_reply(claim("Ship after the load test passes.", "om-ship", act="opinion"))
    responder = MeetingResponder(
        cast(Any, _Agent(plan)),
        NoHistory(),
        journal=journal,
        book_source=BookSource(
            registry=source_registry(
                owner_model={
                    "om-ship": OwnerModelSource(
                        "Ship after the load test passes.", "room_speakable", kind="position"
                    )
                }
            )
        ),
        critic=cast(Any, critic),
        participation_level="contributor",
    )

    chunk = await responder.respond([_attention_event()], lambda: None)

    assert chunk.text == ""
    assert critic.calls == []
    rejected = journal.events("speech_rejected")
    assert rejected[0]["reason"] == "level_blocked"
    assert rejected[0]["authority_level"] == "contributor"


async def test_an_observer_responder_never_calls_the_agent() -> None:
    agent = _PlainAgent()
    responder = MeetingResponder(cast(Any, agent), NoHistory(), participation_level="observer")

    chunk = await responder.respond([event("t1", "Twin, are you there?")], lambda: None)
    streamed = [
        piece
        async for piece in responder.stream_sentences(
            [event("t2", "hi")], lambda: None, request_id="r1"
        )
    ]

    assert chunk.text == ""
    assert streamed == []
    assert agent.calls == 0


async def test_an_observer_actor_drops_finals_and_journals_the_block() -> None:
    journal = FakeJournal()
    actor = FloorActor(
        build_turn_graph(),
        ActorWiring(
            journal=journal,
            responder=OneSentenceResponder(),
            ingress=IngressOptions(addressing_names=("Twin",), observer=True),
        ),
    )

    decision = await actor.handle_final(final_event("f1", "Twin, are you there?"))

    assert decision is None
    assert "speech_blocked" in journal.names
    blocked = journal.fields[journal.names.index("speech_blocked")]
    assert blocked["authority_level"] == "observer"
    assert blocked["transcript_id"] == "f1"


class _StubJudge:
    def __init__(self, verdict: TurnJudgement) -> None:
        self._verdict = verdict

    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        del window
        return self._verdict


async def test_policy_decided_carries_the_authority_level() -> None:
    journal = RecordingJournal()
    window = JudgeWindow(earlier=(), latest=JudgeLine(speaker="ayu", text="Rani, hi"))
    state = ParticipationState(
        window=window,
        context=ParticipationContext(addressed=True),
        transcript_id="t1",
        last_participation=None,
        decision_source=None,
    )

    await participate(
        state,
        ParticipationRuntime(
            journal=journal,
            thresholds=JudgeThresholds(reply=0.6, clarify=0.5),
            cache=JudgeCache(_StubJudge(judged_claim())),
            authority_level="owner-voice",
        ),
    )

    assert journal.events("policy_decided")[0]["authority_level"] == "owner-voice"


async def test_an_observer_configured_after_construction_drops_finals() -> None:
    journal = FakeJournal()
    actor = FloorActor(
        build_turn_graph(),
        ActorWiring(
            journal=journal,
            responder=OneSentenceResponder(),
            ingress=IngressOptions(addressing_names=("Twin",)),
        ),
    )
    actor.configure_participation_level("observer")

    decision = await actor.handle_final(final_event("f9", "Twin, are you there?"))

    assert decision is None
    assert "speech_blocked" in journal.names


async def test_an_addressed_actor_blocks_attention_before_queueing() -> None:
    journal = FakeJournal()
    actor = FloorActor(
        build_turn_graph(),
        ActorWiring(
            journal=journal,
            responder=OneSentenceResponder(),
            ingress=IngressOptions(addressing_names=("Twin",)),
        ),
    )

    actor.configure_participation_level("addressed")
    accepted = actor.receive_attention(_attention_event(), channel="voice")

    assert accepted is False
    assert "speech_blocked" in journal.names
