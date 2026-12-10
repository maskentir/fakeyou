import asyncio
from collections.abc import AsyncIterator
from typing import Any

import pytest

from fakeyou.conversation.reply_draft import (
    DraftKey,
    DraftRequest,
    HeldEffects,
    ReplyDraft,
    ReplyDrafts,
    ToolUse,
)
from fakeyou.conversation.reply_planner import ReplyIntent, SpokenChunk

KEY = DraftKey(("e1",), "twin, are you there?", (), owner_claim=False, history=3)
OTHER_KEY = DraftKey(("e1",), "twin, are you there?", ("memory",), owner_claim=False, history=3)


class Journal:
    def __init__(self) -> None:
        self.rows: list[tuple[str, dict[str, Any]]] = []

    def record(self, event: str, *, source: str, **fields: Any) -> None:
        self.rows.append((event, {"source": source, **fields}))

    def reasons(self, event: str) -> list[object]:
        return [fields.get("reason") for name, fields in self.rows if name == event]


class Model:
    def __init__(self, *texts: str, fail: Exception | None = None) -> None:
        self.texts = texts
        self.fail = fail
        self.release = asyncio.Event()
        self.cancelled = False

    async def stream(self) -> AsyncIterator[SpokenChunk]:
        try:
            for index, text in enumerate(self.texts):
                if index:
                    await self.release.wait()
                yield SpokenChunk(text=text, language="en")
            if self.fail is not None:
                raise self.fail
        except asyncio.CancelledError:
            self.cancelled = True
            raise


class Control:
    def __init__(self) -> None:
        self.applied: list[str] = []

    def intent(self, intent: ReplyIntent) -> str | None:
        self.applied.append(intent)
        return "last line" if intent == "repeat" else None

    def language(self, language: str) -> None:
        self.applied.append(f"language:{language}")


def request(
    model: Model,
    key: DraftKey = KEY,
    effects: HeldEffects | None = None,
    tool: ToolUse | None = None,
) -> DraftRequest:
    return DraftRequest(
        key,
        f"{key.transcript_ids[-1]}:draft",
        model.stream(),
        effects or HeldEffects(),
        tool or ToolUse(),
    )


async def opened(drafts: ReplyDrafts, draft_request: DraftRequest) -> None:
    async def opener() -> DraftRequest:
        return draft_request

    drafts.start(draft_request.key.transcript_ids[-1], opener)
    await asyncio.sleep(0)
    await asyncio.sleep(0)


async def test_a_draft_replays_what_it_buffered_and_then_what_arrives_live() -> None:
    model = Model("First sentence.", "Second sentence.")
    draft = ReplyDraft(request(model))
    await asyncio.sleep(0.01)

    heard: list[str] = []

    async def listen() -> None:
        async for chunk in draft.replay():
            heard.append(chunk.text)

    listening = asyncio.create_task(listen())
    await asyncio.sleep(0.01)
    assert heard == ["First sentence."]
    model.release.set()
    await listening

    assert heard == ["First sentence.", "Second sentence."]


async def test_a_draft_raises_the_model_failure_to_the_turn_that_uses_it() -> None:
    draft = ReplyDraft(request(Model("Partial.", fail=TimeoutError())))

    with pytest.raises(TimeoutError):
        async for _chunk in draft.replay():
            pass


async def test_a_turn_that_stops_listening_cancels_the_model_stream() -> None:
    model = Model("First sentence.", "Never heard.")
    draft = ReplyDraft(request(model))
    replay = draft.replay()

    assert (await anext(replay)).text == "First sentence."
    await replay.aclose()

    assert model.cancelled


async def test_a_taken_draft_that_never_replays_can_still_be_cancelled() -> None:
    model = Model("First sentence.", "Never heard.")
    draft = ReplyDraft(request(model))
    await asyncio.sleep(0.01)

    await draft.cancel()

    assert model.cancelled


def test_held_effects_change_nothing_until_released() -> None:
    control = Control()
    effects = HeldEffects()
    effects.bind(control.intent, control.language)

    assert effects.intent("louder") is None
    effects.language("en")
    assert control.applied == []

    effects.release()

    assert control.applied == ["louder", "language:en"]


def test_a_repeat_is_answered_while_drafting_because_it_only_reads() -> None:
    control = Control()
    effects = HeldEffects()
    effects.bind(control.intent, control.language)

    assert effects.intent("repeat") == "last line"


async def test_a_dropped_draft_never_applies_its_effects() -> None:
    control = Control()
    effects = HeldEffects()
    effects.bind(control.intent, control.language)
    effects.intent("shorter")
    drafts = ReplyDrafts(Journal())
    await opened(drafts, request(Model("Yes."), effects=effects))

    assert drafts.take(OTHER_KEY) is None
    await drafts.close()

    assert control.applied == []


async def test_an_accepted_draft_applies_its_effects_and_forwards_tool_use() -> None:
    control = Control()
    effects = HeldEffects()
    effects.bind(control.intent, control.language)
    effects.intent("shorter")
    tool = ToolUse()
    tool.start()
    drafts = ReplyDrafts(Journal())
    await opened(drafts, request(Model("Yes."), effects=effects, tool=tool))
    turn_tools: list[str] = []

    draft = drafts.take(KEY)
    assert draft is not None
    draft.accept(lambda: turn_tools.append("started"))
    tool.start()

    assert control.applied == ["shorter"]
    assert turn_tools == ["started", "started"]
    await drafts.close()


async def test_a_matching_turn_takes_the_draft_and_journals_it() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))

    draft = drafts.take(KEY)

    assert draft is not None
    assert [name for name, _ in journal.rows] == ["reply_draft_started", "reply_draft_accepted"]
    assert journal.rows[1][1]["request_id"] == "e1:draft"
    await drafts.close()


async def test_a_turn_planned_differently_drops_the_draft_and_cancels_the_model() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    model = Model("Yes, I am here.", "Never heard.")
    await opened(drafts, request(model))

    assert drafts.take(OTHER_KEY) is None
    await drafts.close()

    assert journal.reasons("reply_draft_dropped") == ["key_mismatch"]
    assert model.cancelled


async def test_a_turn_admitted_before_the_draft_opened_does_not_wait_for_it() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    never = asyncio.Event()

    async def opener() -> DraftRequest:
        await never.wait()
        return request(Model("Too late."))

    drafts.start("e1", opener)

    assert drafts.take(KEY) is None
    assert journal.reasons("reply_draft_dropped") == ["not_ready"]


async def test_a_batch_that_contains_the_drafted_final_releases_its_draft() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    model = Model("Yes, I am here.", "Never heard.")
    await opened(drafts, request(model))

    drafts.drop(["e1", "e2"], "unused")
    await drafts.close()

    assert journal.reasons("reply_draft_dropped") == ["unused"]
    assert model.cancelled


async def test_a_new_utterance_supersedes_the_previous_draft() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    first = Model("Old answer.", "Never heard.")
    await opened(drafts, request(first))

    await opened(
        drafts,
        request(Model("New answer."), DraftKey(("e2",), "next", (), owner_claim=False, history=4)),
    )
    await drafts.close()

    assert journal.reasons("reply_draft_dropped") == ["superseded", "closed"]
    assert first.cancelled


async def test_dropping_another_utterance_keeps_the_current_draft() -> None:
    drafts = ReplyDrafts(Journal())
    await opened(drafts, request(Model("Yes, I am here.")))

    drafts.drop(["e0"], "not_admitted")

    assert drafts.take(KEY) is not None
    await drafts.close()


async def test_closing_survives_an_opener_that_failed() -> None:
    drafts = ReplyDrafts(Journal())

    async def opener() -> DraftRequest:
        raise RuntimeError("planning failed")

    drafts.start("e1", opener)
    await asyncio.sleep(0)

    await drafts.close()


async def test_a_key_mismatch_drops_journals_the_differing_fields() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))

    assert drafts.take(OTHER_KEY) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["reason"] == "key_mismatch"
    assert dropped[0]["mismatch"] == "evidence_needs"


async def test_a_request_only_mismatch_is_named_in_the_drop() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))
    changed = DraftKey(
        ("e1",), "twin, are you there? (outcome note)", (), owner_claim=False, history=3
    )

    assert drafts.take(changed) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["mismatch"] == "request"


async def test_a_history_only_mismatch_is_named_in_the_drop() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))
    changed = DraftKey(("e1",), "twin, are you there?", (), owner_claim=False, history=4)

    assert drafts.take(changed) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["mismatch"] == "history"


async def test_a_multi_field_mismatch_is_named_in_field_order() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))
    changed = DraftKey(
        ("e1",), "twin, are you there? (outcome note)", ("memory",), owner_claim=True, history=4
    )

    assert drafts.take(changed) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["mismatch"] == "request,evidence_needs,owner_claim,history"


async def test_an_interim_draft_is_adopted_for_a_matching_final_participant() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e-interim",),
        "twin, are you there?",
        (),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e-interim", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final_key = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    draft = drafts.take(final_key)

    assert draft is not None
    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted[0].get("interim") is True
    await drafts.close()


async def test_an_interim_draft_for_another_participant_is_never_taken() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e-interim",),
        "twin, are you there?",
        (),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e-interim", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    other = DraftKey(
        ("e1",),
        "twin, are you there?",
        (),
        owner_claim=False,
        history=3,
        participant_id="Budi",
    )

    assert drafts.take(other) is None
    assert [name for name, _ in journal.rows] == ["reply_draft_started"]
    await drafts.close()


async def test_an_interim_draft_with_different_evidence_needs_is_dropped() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e-interim",),
        "twin, are you there?",
        ("memory",),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e-interim", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final_key = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    assert drafts.take(final_key) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["mismatch"] == "transcript_ids,evidence_needs"


async def test_a_participant_only_mismatch_is_named_in_the_drop() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    await opened(drafts, request(Model("Yes, I am here.")))
    changed = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    assert drafts.take(changed) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["mismatch"] == "participant_id"


async def test_a_language_note_flip_is_not_bridge_adopted() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e-interim",),
        "twin, are you there?\n[System: The participant spoke English; answer in English.]",
        (),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e-interim", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final_key = DraftKey(
        ("e1",),
        "twin, are you there?\n[System: The participant spoke Indonesian; answer in Indonesian.]",
        (),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    assert drafts.take(final_key) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["reason"] == "key_mismatch"


async def test_a_prefix_draft_adopts_when_revalidation_passes() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)
    final_key = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    draft = drafts.take(final_key, lambda opened: opened.texts() == ("Yes, I am here.",))
    assert draft is not None
    await drafts.close()

    accepted = [fields for name, fields in journal.rows if name == "reply_draft_accepted"]
    assert accepted[0].get("interim") is True
    assert accepted[0].get("prefix_revalidated") is True


async def test_a_prefix_draft_drops_when_revalidation_fails_or_is_absent() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    final_key = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )
    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert drafts.take(final_key, lambda _opened: False) is None

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert drafts.take(final_key) is None
    await drafts.close()

    assert journal.reasons("reply_draft_dropped") == [
        "revalidation_failed",
        "revalidation_failed",
    ]


async def test_a_diverged_draft_still_drops_as_key_mismatch() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    final_key = DraftKey(
        ("e1",), "twin, who else is here?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    assert drafts.take(final_key, lambda _opened: True) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["reason"] == "key_mismatch"
    assert "request" in dropped[0]["mismatch"]


async def test_a_raising_revalidator_drops_the_prefix_draft() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)

    def boom(_draft: ReplyDraft) -> bool:
        raise TypeError("responder does not support revalidation")

    final_key = DraftKey(
        ("e1",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    assert drafts.take(final_key, boom) is None
    await drafts.close()

    assert journal.reasons("reply_draft_dropped") == ["revalidation_failed"]


async def test_a_prefix_draft_with_subset_evidence_adopts_after_revalidation() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)
    final_key = DraftKey(
        ("e1",),
        "twin, are you there?",
        ("participant",),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    draft = drafts.take(final_key, lambda _opened: True)

    assert draft is not None
    await drafts.close()


async def test_an_exact_spoken_draft_with_subset_evidence_still_drops() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there?", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)
    final_key = DraftKey(
        ("e1",),
        "twin, are you there?",
        ("participant",),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    assert drafts.take(final_key, lambda _opened: True) is None
    await drafts.close()

    dropped = [fields for name, fields in journal.rows if name == "reply_draft_dropped"]
    assert dropped[0]["reason"] == "key_mismatch"
    assert dropped[0]["mismatch"] == "transcript_ids,evidence_needs"


async def test_a_byte_identical_noted_draft_adopts_without_fragment_parsing() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    noted = "twin, are you there?\n[System: Look at the shared screen carefully.]"
    interim_key = DraftKey(("e0",), noted, (), owner_claim=False, history=3, participant_id="Ana")

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)
    final_key = DraftKey(("e1",), noted, (), owner_claim=False, history=3, participant_id="Ana")

    assert drafts.take(final_key) is not None
    await drafts.close()


async def test_a_prefix_draft_without_a_language_note_adopts_against_a_noted_final() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",), "twin, are you there", (), owner_claim=False, history=3, participant_id="Ana"
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="Ana")
    await asyncio.sleep(0.1)
    final_key = DraftKey(
        ("e1",),
        "twin, are you there?\n[System: The participant spoke English; answer in English.]",
        (),
        owner_claim=False,
        history=3,
        participant_id="Ana",
    )

    assert drafts.take(final_key, lambda _opened: True) is not None
    await drafts.close()


async def test_a_prefix_draft_survives_stt_punctuation_insertions() -> None:
    journal = Journal()
    drafts = ReplyDrafts(journal)
    interim_key = DraftKey(
        ("e0",),
        "Rani Twin when does the beta launch",
        (),
        owner_claim=False,
        history=3,
        participant_id="unknown",
    )

    async def opener() -> DraftRequest:
        return request(Model("Yes, I am here."), key=interim_key)

    drafts.start("e0", opener, interim=True, participant_id="unknown")
    await asyncio.sleep(0.1)
    final_key = DraftKey(
        ("e1",),
        "Rani Twin, when does the beta launch?",
        (),
        owner_claim=False,
        history=3,
        participant_id="unknown",
    )

    assert drafts.take(final_key, lambda _opened: True) is not None
    await drafts.close()
