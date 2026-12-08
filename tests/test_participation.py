import pytest

from fakeyou.conversation.participation_decision import ParticipationDecision
from fakeyou.conversation.participation_graph import (
    JudgeThresholds,
    ParticipationRuntime,
    ParticipationState,
    decision_of,
    fallback_decision,
    judge_failure_code,
    participate,
)
from fakeyou.conversation.turn_judge import JudgeCache, JudgeLine, JudgeWindow, TurnJudgement
from fakeyou.foundation.participation import (
    ParticipationContext,
    TwinIdentity,
    is_vocative,
    mentions_whole_phrase,
    normalize_name,
)

THRESHOLDS = JudgeThresholds(reply=0.6, clarify=0.5)


def judgement(**changes: object) -> TurnJudgement:
    values: dict[str, object] = {
        "heard": "When is the demo?",
        "finished": True,
        "backchannel": False,
        "addressee": "twin",
        "action": "reply",
        "confidence": 0.9,
        "owner_claim": False,
    }
    return TurnJudgement.model_validate(values | changes)


def test_a_room_check_needs_a_name_or_the_sole_human_responder() -> None:
    check = judgement(logistics_check=True, confidence=1.0)

    assert decision_of(check, THRESHOLDS).reason_code == "judge_room_check"
    assert decision_of(check, THRESHOLDS, named=True).decision == "speak"
    assert decision_of(check, THRESHOLDS, sole_human_responder=True).decision == "speak"


def test_a_confident_reply_is_spoken() -> None:
    decision = decision_of(judgement(), THRESHOLDS)

    assert (decision.decision, decision.reason_code) == ("speak", "judge_reply")


def test_a_reply_below_the_threshold_stays_silent() -> None:
    decision = decision_of(judgement(confidence=0.4), THRESHOLDS)

    assert (decision.decision, decision.reason_code) == ("silent", "judge_below_threshold")


def test_a_clarify_uses_its_own_threshold() -> None:
    assert decision_of(judgement(action="clarify", confidence=0.55), THRESHOLDS).decision == (
        "clarify"
    )
    assert decision_of(judgement(action="clarify", confidence=0.45), THRESHOLDS).decision == (
        "silent"
    )


def test_staying_silent_needs_no_confidence() -> None:
    decision = decision_of(
        judgement(action="stay_silent", addressee="someone_else", confidence=0.1), THRESHOLDS
    )

    assert (decision.decision, decision.reason_code) == ("silent", "judge_stay_silent")


def test_a_named_stay_silent_is_overridden_by_deterministic_addressing() -> None:
    exact = judgement(action="stay_silent", addressee="twin", confidence=0.95)
    room = judgement(action="stay_silent", addressee="everyone", confidence=0.95)

    assert (d := decision_of(exact, THRESHOLDS, named=True)).decision == "speak"
    assert d.reason_code == "addressed_override"
    assert decision_of(room, THRESHOLDS, named=True).decision == "speak"
    assert decision_of(exact, THRESHOLDS).decision == "silent"


def test_the_addressed_override_respects_its_bounds() -> None:
    silent = {"action": "stay_silent", "confidence": 0.95}

    assert (
        decision_of(judgement(addressee="someone_else", **silent), THRESHOLDS, named=True).decision
        == "silent"
    )
    assert (
        decision_of(judgement(finished=False, **silent), THRESHOLDS, named=True).decision
        == "silent"
    )
    assert (
        decision_of(judgement(backchannel=True, **silent), THRESHOLDS, named=True).decision
        == "silent"
    )
    assert (
        decision_of(judgement(**silent), THRESHOLDS, named=True, twin_busy=True).decision
        == "silent"
    )
    assert (
        decision_of(
            judgement(action="stay_silent", addressee="twin", confidence=0.1),
            THRESHOLDS,
            named=True,
        ).decision
        == "speak"
    )
    assert (
        decision_of(
            judgement(action="clarify", addressee="everyone", confidence=0.95),
            THRESHOLDS,
            named=True,
        ).reason_code
        == "addressed_override"
    )
    assert (
        decision_of(
            judgement(action="stay_silent", addressee="unclear", confidence=0.95),
            THRESHOLDS,
            named=True,
        ).decision
        == "speak"
    )
    assert (
        decision_of(
            judgement(action="stay_silent", logistics_check=True, confidence=0.95),
            THRESHOLDS,
            named=True,
        ).decision
        == "speak"
    )


def test_the_addressed_override_carries_the_judgement_fields() -> None:
    decision = decision_of(
        judgement(action="stay_silent", meet_action="raise_hand", confidence=0.95),
        THRESHOLDS,
        named=True,
    )

    assert decision.decision == "speak"
    assert decision.meet_action == "raise_hand"


def test_a_named_reply_to_the_room_is_not_downgraded_but_someone_else_is() -> None:
    room = judgement(addressee="everyone", confidence=0.95)
    other = judgement(addressee="someone_else", confidence=0.95)

    decision = decision_of(room, THRESHOLDS, named=True)
    assert (decision.decision, decision.reason_code) == ("speak", "addressed_override")
    assert decision_of(other, THRESHOLDS, named=True).reason_code == "judge_not_addressed"


def test_a_backchannel_is_carried_to_the_decision() -> None:
    decision = decision_of(judgement(action="stay_silent", backchannel=True), THRESHOLDS)

    assert decision.backchannel is True


def test_without_a_judge_only_a_named_line_gets_a_reply() -> None:
    assert (
        fallback_decision(ParticipationContext(addressed=True, vocative=True)).decision == "speak"
    )
    assert (
        fallback_decision(ParticipationContext(addressed=True, vocative=False)).decision == "silent"
    )
    assert fallback_decision(ParticipationContext(addressed=True)).decision == "speak"
    assert fallback_decision(ParticipationContext(addressed=False)).decision == "silent"


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(), "judge_timeout"),
        (ConnectionError(), "judge_unavailable"),
        (None, "judge_unavailable"),
    ],
)
def test_judge_failures_have_codes(error: BaseException | None, code: str) -> None:
    assert judge_failure_code(error) == code


def test_vocative_matches_name_at_utterance_start() -> None:
    assert is_vocative("Rani Twin, when is the demo?", ["Rani Twin"])
    assert is_vocative("rani twin when is the demo?", ["Rani Twin"])
    assert is_vocative("Twin: hello", ["Twin"])
    assert is_vocative("Rani Twin", ["Rani Twin"])
    assert not is_vocative("About Rani Twin yesterday", ["Rani Twin"])
    assert not is_vocative("He said Rani Twin agrees", ["Rani Twin"])
    assert not is_vocative("Rani Twinagrees yes?", ["Rani Twin"])
    assert not is_vocative("Hello", ["Rani Twin"])
    assert not is_vocative("Rani Twin, hello", ["", "  "])


def test_vocative_matches_a_name_right_after_one_opening_word() -> None:
    assert is_vocative("Hi Rani, can you hear me?", ["Rani"])
    assert is_vocative("Okay Rani, stop.", ["Rani"])
    assert is_vocative("Hey Rani Twin: one question", ["Rani Twin"])
    assert not is_vocative("Ask Rani about it", ["Rani"])
    assert not is_vocative("I told Rani, and she agreed", ["Rani"])


def test_vocative_matches_a_greeted_name_in_a_live_exact_name_line() -> None:
    assert is_vocative("Hello, Fakeyou Twin DI-3 AI.", ["Fakeyou Twin DI-3"])
    assert is_vocative("Uh hello Fakeyou Twin DI-3 AI.", ["Fakeyou Twin DI-3"])
    assert is_vocative("Or hello Harun.", ["Harun"])
    assert is_vocative("Selamat pagi, Rani Twin.", ["Rani Twin"])
    assert not is_vocative("Hello said Rani Twin agrees", ["Rani Twin"])
    assert not is_vocative("He said Rani Twin agrees", ["Rani Twin"])


def test_a_name_closing_the_line_is_not_a_vocative() -> None:
    assert not is_vocative("Can you hear me, Rani?", ["Rani"])


def test_vocative_tries_every_alias() -> None:
    assert is_vocative("Twin, hello", ["Rani Twin", "Twin"])
    assert is_vocative("Rani Twin, hello", ["Rani Twin", "Twin"])
    assert not is_vocative("Twinx, hello", ["Rani Twin", "Twin"])


def test_a_name_counts_only_as_a_whole_phrase() -> None:
    assert mentions_whole_phrase("so Rani, what now?", "Rani")
    assert not mentions_whole_phrase("Ranita said so", "Rani")
    assert not mentions_whole_phrase("anything", " ")


def test_names_match_across_speech_recognition_punctuation() -> None:
    assert mentions_whole_phrase("Hello Fakeyou Twin DI3 AI.", "Fakeyou Twin DI-3")
    assert mentions_whole_phrase("Hello, Fakeyou Twin DI-3 AI.", "Fakeyou Twin DI3")
    assert is_vocative("Fakeyou Twin DI3, hello", ["Fakeyou Twin DI-3"])
    assert not mentions_whole_phrase("hello fakeyou twin di30", "Fakeyou Twin DI-3")
    assert normalize_name("Fakeyou Twin DI-3") == normalize_name("fakeyou twin di3")


def test_the_twin_identity_unites_every_name_it_answers_to() -> None:
    identity = TwinIdentity(
        roster_name="Fakeyou Twin DI-3",
        display_name="Harun Nur Rasyid",
        owner_names=("Harun Nur Rasyid",),
        wake_phrases=("Hey Twin",),
    )

    assert identity.twin_names == (
        "Hey Twin",
        "Fakeyou Twin DI-3",
        "Harun Nur Rasyid",
    )
    assert identity.diverges


def test_a_vocative_at_the_start_still_needs_a_following_break() -> None:
    assert not is_vocative("Rani's twin agreements differ", ["Rani"])
    assert not is_vocative("(Rani Twin) hello", ["Rani Twin"])
    assert is_vocative("Rani Twin: hello", ["Rani"])


def test_names_match_across_resplit_tokens() -> None:
    assert mentions_whole_phrase("ranit win is here", "Rani Twin")
    assert mentions_whole_phrase("hello rani_twin there", "Rani Twin")
    assert mentions_whole_phrase("FakeyouTwin, are you there?", "Fakeyou Twin")


def test_the_twin_identity_dedupes_names_that_normalize_equal() -> None:
    identity = TwinIdentity(roster_name="Fakeyou Twin DI3", display_name="Fakeyou Twin DI-3")

    assert identity.twin_names == ("Fakeyou Twin DI3",)
    assert not identity.diverges


@pytest.mark.parametrize("addressee", ["everyone", "unclear", "someone_else"])
def test_a_reply_not_addressed_to_the_twin_stays_silent(addressee: str) -> None:
    decision = decision_of(judgement(addressee=addressee, confidence=0.95), THRESHOLDS)

    assert (decision.decision, decision.reason_code) == ("silent", "judge_not_addressed")


def test_an_unfinished_or_backchannel_reply_stays_silent() -> None:
    assert decision_of(judgement(finished=False), THRESHOLDS).decision == "silent"
    assert decision_of(judgement(backchannel=True), THRESHOLDS).decision == "silent"


def test_a_clarify_to_the_room_is_suppressed() -> None:
    decision = decision_of(
        judgement(action="clarify", addressee="everyone", confidence=0.95), THRESHOLDS
    )

    assert (decision.decision, decision.reason_code) == ("silent", "judge_not_addressed")


def test_an_unnamed_reply_needs_the_higher_threshold() -> None:
    assert decision_of(judgement(confidence=0.80), THRESHOLDS, named=False).decision == "silent"
    assert decision_of(judgement(confidence=0.90), THRESHOLDS, named=False).decision == "speak"


def test_a_named_reply_keeps_the_reply_threshold() -> None:
    assert decision_of(judgement(confidence=0.65), THRESHOLDS, named=True).decision == "speak"
    assert decision_of(judgement(confidence=0.65), THRESHOLDS, named=False).decision == "silent"


class RecordingJournal:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, object]]] = []

    def record(self, event: str, **fields: object) -> None:
        self.events.append((event, fields))


async def test_others_speaking_holds_the_floor_without_asking_the_judge() -> None:
    journal = RecordingJournal()
    state = ParticipationState(
        window=None,
        context=ParticipationContext(addressed=True, others_speaking=True),
        transcript_id="t1",
        last_participation=None,
        decision_source=None,
    )

    verdict = await participate(
        state,
        ParticipationRuntime(journal=journal, thresholds=JudgeThresholds(reply=0.6, clarify=0.5)),
    )

    decision = verdict["last_participation"]
    assert isinstance(decision, ParticipationDecision)
    assert verdict["decision_source"] == "floor"
    assert decision.reason_code == "floor_occupied"
    assert [event for event, _ in journal.events] == ["policy_decided"]


async def test_without_a_judge_the_named_line_falls_back_to_speaking() -> None:
    journal = RecordingJournal()
    state = ParticipationState(
        window=None,
        context=ParticipationContext(addressed=True),
        transcript_id="t1",
        last_participation=None,
        decision_source=None,
    )

    verdict = await participate(
        state,
        ParticipationRuntime(journal=journal, thresholds=JudgeThresholds(reply=0.6, clarify=0.5)),
    )

    decision = verdict["last_participation"]
    assert isinstance(decision, ParticipationDecision)
    assert verdict["decision_source"] == "fallback"
    assert decision.decision == "speak"


async def test_a_window_without_a_judge_cache_falls_back_instead_of_judging() -> None:
    journal = RecordingJournal()
    window = JudgeWindow(earlier=(), latest=JudgeLine(speaker="ayu", text="Rani, are you there?"))
    state = ParticipationState(
        window=window,
        context=ParticipationContext(addressed=True),
        transcript_id="t1",
        last_participation=None,
        decision_source=None,
    )

    verdict = await participate(
        state,
        ParticipationRuntime(journal=journal, thresholds=JudgeThresholds(reply=0.6, clarify=0.5)),
    )

    assert verdict["decision_source"] == "fallback"
    assert [event for event, _ in journal.events] == ["policy_decided"]


class _StubJudge:
    def __init__(self, verdict: TurnJudgement) -> None:
        self._verdict = verdict

    async def judge(self, window: JudgeWindow) -> TurnJudgement:
        del window
        return self._verdict


async def test_an_addressed_line_compels_a_reply_when_the_judge_stays_silent() -> None:
    journal = RecordingJournal()
    silent_judgement = judgement(action="stay_silent", addressee="twin", confidence=0.95)
    window = JudgeWindow(
        earlier=(),
        latest=JudgeLine(speaker="ayu", text="Hello, Fakeyou Twin DI-3 AI."),
        names_twin=True,
    )
    state = ParticipationState(
        window=window,
        context=ParticipationContext(addressed=True),
        transcript_id="t1",
        last_participation=None,
        decision_source=None,
    )

    verdict = await participate(
        state,
        ParticipationRuntime(
            journal=journal,
            thresholds=JudgeThresholds(reply=0.6, clarify=0.5),
            cache=JudgeCache(_StubJudge(silent_judgement)),
        ),
    )

    decision = verdict["last_participation"]
    assert isinstance(decision, ParticipationDecision)
    assert (decision.decision, decision.reason_code) == ("speak", "addressed_override")
    assert journal.events[0][1]["reason"] == "addressed_override"
