from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import get_args

from fakeyou.conversation.contribution import OwnerModelSource, RecalledFact, source_registry
from fakeyou.conversation.reply_planner import SpeechGate, planned_reply
from fakeyou.conversation.speech_book import BookSource, TurnEvidence, fact_book
from fakeyou.foundation.participation import ParticipationLevel
from fakeyou.perception.view import ScreenFact
from fakeyou.session.speech import ClaimBasis, ClaimHeader, check_claim
from tests._conversation_support import claim, plan_reply

TRIGGER = "The shared screen changed to Launch Timeline: beta slips to 20 October"
REGISTRY = source_registry(
    brief_facts={"demo-date": "The synthetic Orchid demo is booked for Friday the 9th."},
    brief_questions={"vendor-needs": "Which synthetic vendor input is missing?"},
    brief_objectives={"blockers": "Find out which synthetic kickoff blocker the vendor hides"},
    owner_model={
        "om-beta": OwnerModelSource(
            "The Orchid beta launch is planned for 14 October 2026", "room_speakable"
        ),
        "om-ship": OwnerModelSource("Ship after the load test passes.", "room_speakable"),
        "om-salary": OwnerModelSource("My salary floor is 90 thousand.", "owner_only"),
    },
)
JAKARTA = "A participant said the venue is Jakarta."
BANDUNG = "The venue is Bandung."
EVERYTHING = frozenset({"explain_facts", "ask_brief_questions"})


def gate(
    *,
    permissions: frozenset[str] = EVERYTHING,
    proactive: bool = False,
    memory: Mapping[str, RecalledFact] | None = None,
    persona_knowledge: bool = True,
    screens: Mapping[str, ScreenFact] | None = None,
) -> SpeechGate:
    source = BookSource(REGISTRY, permissions, persona_knowledge)
    return SpeechGate(
        lambda: fact_book(
            source, heard=TRIGGER, observed="", memory=memory or {}, screens=screens or {}
        ),
        proactive=proactive,
    )


def spoken(reply: str, speech_gate: SpeechGate) -> str:
    return planned_reply(reply, max_sentences=2, language="en", speech_gate=speech_gate).text


def say(
    text: str,
    speech_gate: SpeechGate,
    refs: Sequence[str] = (),
    *,
    act: str = "fact",
    commits_owner: bool = False,
) -> str:
    return spoken(plan_reply(claim(text, *refs, act=act), commits_owner=commits_owner), speech_gate)


def recall(text: str, speech_gate: SpeechGate, ref: str) -> str:
    return spoken(plan_reply(claim(text, ref, basis="memory")), speech_gate)


def owner_claim(ref: str) -> ClaimHeader:
    return ClaimHeader.model_validate(claim("", ref))


def test_a_cited_owner_fact_is_spoken() -> None:
    text = "The beta actually launches on 14 October."

    assert say(text, gate(), refs=["om-beta"]) == text


def test_an_uncited_number_is_replaced_by_an_honest_unknown() -> None:
    assert say("The beta launches on 3 November.", gate()) == (
        "I'm not sure about that, so I'd rather not guess."
    )


def test_a_number_the_room_said_needs_no_citation() -> None:
    assert say("So it slips to 20 October.", gate()) == "So it slips to 20 October."


def test_brief_facts_need_the_explain_permission() -> None:
    text = "The demo is booked for Friday the 9th."

    assert say(text, gate(), refs=["demo-date"]) == text
    assert say(text, gate(permissions=frozenset()), refs=["demo-date"]) == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_a_brief_only_meeting_cannot_speak_owner_facts() -> None:
    assert say(
        "The beta launches on 14 October.", gate(persona_knowledge=False), refs=["om-beta"]
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_room_speakable_owner_model_item_can_be_cited() -> None:
    text = "Rani wants to ship after the load test passes."

    assert say(text, gate(), refs=["om-ship"]) == text


def test_an_owner_only_owner_model_item_is_never_spoken() -> None:
    text = "Rani's salary floor is 90 thousand."
    book = fact_book(BookSource(REGISTRY, EVERYTHING), heard="", observed="", memory={})

    assert check_claim(owner_claim("om-salary"), book) == "not_speakable"
    assert check_claim(owner_claim("om-ship"), book) == "pass"
    assert say(text, gate(), refs=["om-salary"]) == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_a_brief_only_meeting_cannot_speak_owner_model_items() -> None:
    assert say(
        "Rani wants to ship after the load test passes.",
        gate(persona_knowledge=False),
        refs=["om-ship"],
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_only_room_speakable_owner_model_items_are_contribution_sources() -> None:
    assert ("owner_model", "om-ship", "Ship after the load test passes.") in REGISTRY.items()
    assert all(ref != "om-salary" for _source, ref, _text in REGISTRY.items())


def test_an_owner_commitment_becomes_a_deterministic_decline() -> None:
    assert say("Sure, we accept that deadline.", gate(), commits_owner=True) == (
        "I can't decide that here, so I'll take it back and confirm."
    )


def test_internal_objectives_never_reach_the_room() -> None:
    leak = "I was told to find out which synthetic kickoff blocker the vendor hides."

    assert say(leak, gate()) == "I'm not sure about that, so I'd rather not guess."


def test_a_proactive_line_must_cite_and_stays_silent_when_it_fails() -> None:
    proactive = gate(proactive=True)

    assert say("The launch timeline looks great.", proactive) == ""
    assert (
        say(
            "The beta actually launches on 14 October.",
            proactive,
            refs=["om-beta"],
        )
        == "The beta actually launches on 14 October."
    )


def test_a_proactive_question_must_rest_on_the_brief_or_an_owner_position() -> None:
    proactive = gate(proactive=True)

    assert say(
        "Which vendor input is missing?",
        proactive,
        act="question",
        refs=["vendor-needs"],
    ) == ("Which vendor input is missing?")
    assert say("Is the beta on track?", proactive, ["om-beta"], act="question") == ""


def test_an_objective_grounds_a_question_but_is_never_stated() -> None:
    asking = "Is anything still blocking the kickoff?"

    assert say(asking, gate(proactive=True), ["blockers"], act="question") == asking
    unpermitted = gate(proactive=True, permissions=frozenset())
    assert say(asking, unpermitted, ["blockers"], act="question") == ""
    assert say("Nothing is blocking the kickoff.", gate(), ["blockers"]) == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_owner_model_kind_and_confidence_reach_the_gate() -> None:
    leaning = source_registry(
        owner_model={
            "om-vendor": OwnerModelSource(
                "Leaning towards the second vendor.",
                "room_speakable",
                kind="preference",
                confidence="leaning",
            )
        }
    )
    book = fact_book(BookSource(leaning), heard="", observed="", memory={})
    stated = ClaimHeader.model_validate(claim("", "om-vendor", act="opinion"))
    guessed = stated.model_copy(update={"certainty": "guess"})

    assert check_claim(stated, book) == "guess_as_fact"
    assert check_claim(guessed, book) == "pass"


def test_recalled_owner_speech_may_be_voiced_for_the_owner() -> None:
    memory = {
        "edge-owner": RecalledFact("Rani prefers weekly demos.", owner_spoken=True),
        "edge-room": RecalledFact("Ayu prefers weekly demos."),
    }
    book = fact_book(BookSource(REGISTRY), heard="", observed="", memory=memory)

    def voiced(ref: str) -> ClaimHeader:
        return ClaimHeader.model_validate(claim("", ref, basis="memory", speaks_as="owner_proxy"))

    assert check_claim(voiced("edge-owner"), book) == "pass"
    assert check_claim(voiced("edge-room"), book) == "speaks_as_mismatch"


def test_recalled_memory_can_be_cited_after_it_was_prefetched() -> None:
    evidence = TurnEvidence()
    evidence.note_memory({"mem-7": RecalledFact("The vendor promised the API for 30 November.")})
    text = "The vendor promised the API for 30 November."

    said = recall(text, gate(memory=evidence.memory()), "mem-7")

    assert said == text
    assert recall(text, gate(), "mem-7") == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_plain_text_is_gated_like_a_plan_without_citations() -> None:
    assert (
        planned_reply("Hello there.", max_sentences=2, language="en", speech_gate=gate()).text
        == "Hello there."
    )


def test_observations_are_kept_per_turn_and_memory_across_turns() -> None:
    evidence = TurnEvidence()
    evidence.note_observed("t1", "Meeting view: Q3 revenue 4.2 million")
    evidence.note_memory({"m1": RecalledFact("one")})
    evidence.note_memory({"m2": RecalledFact("two")})

    assert evidence.observed("t1") == "Meeting view: Q3 revenue 4.2 million"
    assert evidence.observed("t2") == ""
    assert evidence.memory() == {"m1": RecalledFact("one"), "m2": RecalledFact("two")}


def test_a_cited_source_time_may_be_spoken() -> None:
    meeting = datetime(2026, 10, 1, 3, 0, tzinfo=UTC)
    owner = datetime(2026, 9, 30, 6, 40, tzinfo=UTC)
    evidence = TurnEvidence()
    evidence.note_memory(
        {"edge-0": RecalledFact("A participant said the venue is Jakarta.", (meeting,))}
    )
    dated_gate = gate(memory=evidence.memory())
    text = "In the meeting on 1 October at 03:00, a participant said the venue is Jakarta."

    assert recall(text, dated_gate, "edge-0") == text
    assert say(text, gate(), refs=[]) == "I'm not sure about that, so I'd rather not guess."
    owner_gate = SpeechGate(
        lambda: fact_book(
            BookSource(
                source_registry(
                    owner_model={
                        "om-venue": OwnerModelSource(
                            "The venue is Bandung.", "room_speakable", since=owner
                        )
                    }
                )
            ),
            heard=TRIGGER,
            observed="",
            memory={},
        )
    )
    owner_text = "Since 30 September the owner's view is that the venue is Bandung."
    assert say(owner_text, owner_gate, refs=["om-venue"]) == owner_text


def test_a_time_from_an_uncited_source_is_still_invented() -> None:
    meeting = datetime(2026, 10, 1, 3, 0, tzinfo=UTC)
    evidence = TurnEvidence()
    evidence.note_memory(
        {"edge-0": RecalledFact("A participant said the venue is Jakarta.", (meeting,))}
    )
    evidence.note_memory({"edge-1": RecalledFact("The budget is open.")})

    text = "On 1 October the budget was opened."

    assert recall(text, gate(memory=evidence.memory()), "edge-1") == (
        "I'm not sure about that, so I'd rather not guess."
    )


def test_a_number_is_grounded_only_by_the_refs_of_its_own_claim() -> None:
    reply = plan_reply(
        claim("The demo is on Friday the 14th.", "demo-date"),
        claim("The beta launches on 14 October.", "om-beta"),
    )
    grounded_in_order = plan_reply(
        claim("The demo is on Friday the 9th.", "demo-date"),
        claim("The beta launches on 14 October.", "om-beta"),
    )

    assert planned_reply(reply, max_sentences=2, language="en", speech_gate=gate()).text == (
        "I'm not sure about that, so I'd rather not guess."
    )
    assert planned_reply(
        grounded_in_order, max_sentences=2, language="en", speech_gate=gate()
    ).text == ("The demo is on Friday the 9th. The beta launches on 14 October.")


SCREEN_FACTS = {
    "screen#1": ScreenFact("Revenue Rows row 42: Q3 revenue 4.2 million", "Budi"),
    "screen#2": ScreenFact("Pricing Plans Pro 299 per month", None),
}


def read_screen(text: str, speech_gate: SpeechGate, ref: str = "screen#1") -> str:
    return spoken(plan_reply(claim(text, ref, basis="screen")), speech_gate)


def test_a_screen_claim_citing_the_screen_it_reads_is_spoken() -> None:
    text = "Row 42 shows Q3 revenue of 4.2 million."

    assert read_screen(text, gate(screens=SCREEN_FACTS)) == text
    assert (
        read_screen(text, gate())
        == "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_a_screen_number_must_come_from_the_cited_screen() -> None:
    assert read_screen("Row 42 shows Q3 revenue of 9.9 million.", gate(screens=SCREEN_FACTS)) == (
        "I'm not sure about that, so I'd rather not guess."
    )
    assert read_screen(
        "The Pro plan is 299 per month.", gate(screens=SCREEN_FACTS), ref="screen#1"
    ) == ("I'm not sure about that, so I'd rather not guess.")


def test_screen_entries_carry_the_presenter() -> None:
    book = fact_book(
        BookSource(REGISTRY, EVERYTHING), heard="", observed="", memory={}, screens=SCREEN_FACTS
    )

    assert book.entries["screen#1"].namespace == "screen"
    assert book.entries["screen#1"].attributed_to == "Budi"
    assert book.entries["screen#2"].attributed_to is None


def test_screens_are_kept_across_turns() -> None:
    evidence = TurnEvidence()
    evidence.note_screens({"screen#1": ScreenFact("Launch Timeline beta 14 October", "Budi")})
    evidence.note_screens({"screen#2": ScreenFact("Pricing Plans Pro 299", None)})

    assert evidence.screens() == {
        "screen#1": ScreenFact("Launch Timeline beta 14 October", "Budi"),
        "screen#2": ScreenFact("Pricing Plans Pro 299", None),
    }


def test_a_grounded_follow_up_question_is_not_held_back() -> None:
    reply = plan_reply(
        claim("The demo is on Friday the 9th.", "demo-date"),
        claim(
            "Which kickoff blocker is the vendor still hiding?",
            "blockers",
            act="question",
            basis="brief",
        ),
    )

    assert planned_reply(reply, max_sentences=3, language="en", speech_gate=gate()).text == (
        "The demo is on Friday the 9th. Which kickoff blocker is the vendor still hiding?"
    )


def test_a_rejected_later_claim_is_dropped_whole() -> None:
    reply = plan_reply(
        claim("The beta launches on 14 October.", "om-beta"),
        claim("Rani wants to ship after the load test. Her floor is 90 thousand.", "om-salary"),
    )

    assert planned_reply(reply, max_sentences=3, language="en", speech_gate=gate()).text == (
        "The beta launches on 14 October."
    )


def self_gate(
    *,
    twin_names: tuple[str, ...] = (),
    owner_names: tuple[str, ...] = (),
    proactive: bool = False,
    persona_knowledge: bool = True,
) -> SpeechGate:
    source = BookSource(
        REGISTRY,
        EVERYTHING,
        persona_knowledge=persona_knowledge,
        twin_names=twin_names,
        owner_names=owner_names,
    )
    return SpeechGate(
        lambda: fact_book(source, heard=TRIGGER, observed="", memory={}, screens={}),
        proactive=proactive,
    )


def say_self(
    text: str, speech_gate: SpeechGate, *, act: str = "fact", speaks_as: str | None = None
) -> str:
    return spoken(plan_reply(claim(text, act=act, basis="self", speaks_as=speaks_as)), speech_gate)


def test_an_identity_claim_on_the_self_basis_is_spoken() -> None:
    assert "self" in get_args(ClaimBasis)
    assert say_self("My name is Rani Twin.", self_gate(twin_names=("Rani Twin",))) == (
        "My name is Rani Twin."
    )
    assert say_self("The owner is Rani.", self_gate(owner_names=("Rani",))) == (
        "The owner is Rani."
    )
    assert say_self("I am here and listening.", self_gate(twin_names=("Rani Twin",))) == (
        "I am here and listening."
    )


def test_a_numbered_name_is_grounded_by_the_self_entries() -> None:
    assert say_self("I am Fakeyou Twin DI-3.", self_gate(twin_names=("Fakeyou Twin DI-3",))) == (
        "I am Fakeyou Twin DI-3."
    )
    assert (
        say_self(
            "I am Fakeyou Twin DI-3.", self_gate(twin_names=("Fakeyou Twin DI-3",)), act="meta"
        )
        == "I am Fakeyou Twin DI-3."
    )


def test_an_invented_number_on_the_self_basis_falls_back_without_a_grounding_name() -> None:
    assert say_self("The launch is on 3 November.", self_gate(twin_names=("Rani Twin",))) == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )
    assert say_self(
        "I am Fakeyou Twin DI-3 on 7 November.",
        self_gate(twin_names=("Fakeyou Twin DI-3",)),
        act="meta",
    ) == ("I'm not sure about that, so I'd rather not guess.")


def test_a_numbered_twin_name_no_longer_grounds_an_external_self_claim() -> None:
    assert say_self(
        "The launch is on 3 November.", self_gate(twin_names=("Fakeyou Twin DI-3",))
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_third_person_confirmation_on_the_self_basis_falls_back() -> None:
    assert say_self(
        "The launch is confirmed to be on Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self(
        "It's confirmed for Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self(
        "The launch's date is Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self(
        "This meeting confirms the launch is on Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_name_reference_on_the_self_basis_is_spoken() -> None:
    assert (
        say_self(
            "Fakeyou Twin is present in this meeting.",
            self_gate(twin_names=("Fakeyou Twin",)),
        )
        == "Fakeyou Twin is present in this meeting."
    )


def test_a_first_person_confirmation_on_the_self_basis_falls_back() -> None:
    assert say_self(
        "I confirm the launch is on 3 November.",
        self_gate(twin_names=("Fakeyou Twin DI-3",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self(
        "I confirm the launch is on Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_self_claim_with_an_ungrounded_weekday_falls_back() -> None:
    assert say_self(
        "I will present on Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_temporal_token_grounded_by_a_self_entry_still_speaks() -> None:
    assert (
        say_self(
            "The owner is April.",
            self_gate(owner_names=("April",)),
        )
        == "The owner is April."
    )


def test_agree_and_guarantee_on_the_self_basis_fall_back() -> None:
    assert say_self(
        "I agree the launch is on Friday.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self(
        "I guarantee the launch is fine.",
        self_gate(twin_names=("Fakeyou Twin",)),
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")


def test_a_meta_refusal_to_confirm_is_still_spoken() -> None:
    assert (
        say_self(
            "I can't confirm that.",
            self_gate(twin_names=("Fakeyou Twin",)),
            act="meta",
        )
        == "I can't confirm that."
    )


def test_an_opinion_on_the_self_basis_still_needs_an_owner_position() -> None:
    assert say_self(
        "I think we should delay.", self_gate(twin_names=("Rani Twin",)), act="opinion"
    ) == ("I don't have anything I can point to that answers that, so I won't guess.")
    assert say_self("What is my name?", self_gate(twin_names=("Rani Twin",)), act="question") == (
        "I don't have anything I can point to that answers that, so I won't guess."
    )


def test_a_self_claim_in_reporting_voice_falls_back() -> None:
    assert say_self(
        "My name is Rani Twin.",
        self_gate(twin_names=("Rani Twin",)),
        speaks_as="reporting",
    ) == ("I'm not sure about that, so I'd rather not guess.")


def test_a_self_claim_citing_refs_falls_back() -> None:
    gate = self_gate(twin_names=("Rani Twin",))
    cited = spoken(plan_reply(claim("My name is Rani Twin.", "self:name:0", basis="self")), gate)
    missing = spoken(plan_reply(claim("My name is Rani Twin.", "self:name:9", basis="self")), gate)

    assert cited == "I don't have anything I can point to that answers that, so I won't guess."
    assert missing == cited


def test_a_proactive_self_claim_stays_silent() -> None:
    assert (
        say_self("My name is Rani Twin.", self_gate(twin_names=("Rani Twin",), proactive=True))
        == ""
    )


def test_the_owner_name_on_the_self_basis_speaks_under_brief_only_scope() -> None:
    assert (
        say_self(
            "The owner is Rani.",
            self_gate(owner_names=("Rani",), persona_knowledge=False),
        )
        == "The owner is Rani."
    )


def _proactive_gate(level: ParticipationLevel) -> SpeechGate:
    registry = source_registry(
        owner_model={
            "om-ship": OwnerModelSource(
                "Ship after the load test passes.", "room_speakable", kind="position"
            )
        }
    )
    source = BookSource(registry, EVERYTHING, persona_knowledge=True)
    return SpeechGate(
        lambda: fact_book(source, heard=TRIGGER, observed="", memory={}),
        proactive=True,
        authority_level=level,
    )


def test_a_proactive_owner_view_is_blocked_below_owner_voice() -> None:
    assert (
        say(
            "Ship after the load test passes.",
            _proactive_gate("contributor"),
            ["om-ship"],
            act="opinion",
        )
        == ""
    )


def test_a_proactive_owner_view_is_spoken_at_owner_voice() -> None:
    assert (
        say(
            "Ship after the load test passes.",
            _proactive_gate("owner-voice"),
            ["om-ship"],
            act="opinion",
        )
        == "Ship after the load test passes."
    )


def test_a_proactive_fact_in_owner_proxy_voice_is_blocked_below_owner_voice() -> None:
    reply = plan_reply(
        claim(
            "Ship after the load test passes.",
            "om-ship",
            act="fact",
            speaks_as="owner_proxy",
        )
    )

    assert spoken(reply, _proactive_gate("contributor")) == ""


def test_a_proactive_fact_in_reporting_voice_citing_a_stance_is_spoken() -> None:
    reply = plan_reply(
        claim(
            "Ship after the load test passes.",
            "om-ship",
            act="fact",
            speaks_as="reporting",
        )
    )

    assert spoken(reply, _proactive_gate("contributor")) == "Ship after the load test passes."
