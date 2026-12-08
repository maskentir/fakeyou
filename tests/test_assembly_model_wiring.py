from typing import Any, override

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

import fakeyou.orchestration.assembly as assembly_module
from fakeyou.config.identifiers import SessionId
from fakeyou.config.settings import Settings
from fakeyou.conversation.session import SessionConfig
from fakeyou.conversation.turn_judge import JudgeLine, JudgeWindow, TurnJudgement
from fakeyou.orchestration.assembly import ModelWiring, TurnBehavior
from fakeyou.orchestration.kernel_port import KernelPort
from tests._cli_support import TEST_OWNER_ID, TEST_TWIN_ID
from tests._conversation_support import event
from tests._persistence_fakes import RecordingJournal

REAL_BUILD_TURN_JUDGE = assembly_module.build_turn_judge


class RecordingJudge:
    def __init__(self) -> None:
        self.windows: list[JudgeWindow] = []

    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        self.windows.append(window)
        return TurnJudgement(
            heard="Rani",
            finished=True,
            backchannel=False,
            addressee="twin",
            action="reply",
            confidence=0.9,
            owner_claim=False,
        )


def _config() -> SessionConfig:
    return SessionConfig(
        owner_id=TEST_OWNER_ID,
        twin_id=TEST_TWIN_ID,
        meeting_id=SessionId("model-wiring"),
        link="https://meet.google.com/abc-defg-hij",
        twin_name="Wiring Twin",
        participant_policy_enabled=False,
    )


async def test_the_conversation_answers_on_the_injected_model(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: dict[str, Any] = {}
    marker = FakeMessagesListChatModel(responses=[])

    def capture(model: Any, **_kwargs: Any) -> Any:
        created["model"] = model
        return None

    monkeypatch.setattr(assembly_module, "create_meeting_agent", capture)

    async with assembly_module.open_conversation(
        settings,
        _config(),
        behavior=TurnBehavior(on_transition=lambda *_args: None),
        models=ModelWiring(reply=lambda: marker),
    ):
        pass

    assert created["model"] is marker


async def test_the_conversation_judges_with_the_injected_judge(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assembly_module, "create_meeting_agent", lambda *_args, **_kwargs: None)
    judge = RecordingJudge()

    async with assembly_module.open_conversation(
        settings,
        _config(),
        behavior=TurnBehavior(on_transition=lambda *_args: None),
        models=ModelWiring(judge=lambda _names: judge),
    ) as turns:
        judging = turns.actor.judging
        assert judging is not None
        await judging.cache.judgement(JudgeWindow((), JudgeLine("ayu", "Rani?")))

    assert len(judge.windows) == 1
    assert judge.windows[0].latest.text == "Rani?"


class MidConfidenceJudge(RecordingJudge):
    @override
    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        judgement = await super().judge(window)
        return judgement.model_copy(update={"confidence": 0.7})


async def test_a_default_session_opens_with_the_policy_on(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assembly_module, "create_meeting_agent", lambda *_args, **_kwargs: None)
    config = SessionConfig(
        owner_id=TEST_OWNER_ID,
        twin_id=TEST_TWIN_ID,
        meeting_id=SessionId("model-wiring"),
        link="https://meet.google.com/abc-defg-hij",
        twin_name="Wiring Twin",
    )

    async with assembly_module.open_conversation(
        settings,
        config,
        behavior=TurnBehavior(on_transition=lambda *_args: None, twin_names=["Wiring Twin"]),
        models=ModelWiring(judge=lambda _names: MidConfidenceJudge()),
    ) as turns:
        quoted = await turns.actor.receive_final(event("t1", "He said Wiring Twin agrees"))
        addressed = await turns.actor.receive_final(event("t2", "Wiring Twin, hello?"))

    assert quoted is not None
    assert quoted.decision == "silent"
    assert addressed is not None
    assert addressed.decision == "speak"


async def test_the_judge_model_choice_is_journaled(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assembly_module, "build_turn_judge", REAL_BUILD_TURN_JUDGE)
    journal = RecordingJournal()

    judge = assembly_module.build_turn_judge(settings, ["Wiring Twin"], journal)

    assert judge is not None
    [row] = journal.events("judge_model_selected")
    assert (row["role"], row["model"]) == ("reply", "model")


async def test_a_judge_that_cannot_be_built_degrades_the_session(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assembly_module, "create_meeting_agent", lambda *_args, **_kwargs: None)
    kernel = KernelPort.for_meeting("model-wiring")
    kernel.call_state("in_call")

    async with assembly_module.open_conversation(
        settings,
        _config(),
        behavior=TurnBehavior(
            on_transition=lambda *_args: None, twin_names=["Wiring Twin"], kernel=kernel
        ),
        models=ModelWiring(judge=lambda _names: None),
    ):
        kernel.drain()
        assert "model_degraded" in kernel.modes()


async def test_without_the_wiring_the_real_factories_are_used(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    built: dict[str, Any] = {}

    def capture_judge(model_settings: Settings, *_args: Any) -> Any:
        built["judge"] = model_settings
        built["args"] = _args
        return None

    monkeypatch.setattr(assembly_module, "create_meeting_agent", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(assembly_module, "build_turn_judge", capture_judge)

    async with assembly_module.open_conversation(
        settings,
        _config(),
        behavior=TurnBehavior(on_transition=lambda *_args: None, owner_names=("Rani",)),
    ):
        pass

    assert built["judge"] is settings
    assert built["args"][-1] == ("Rani",)
