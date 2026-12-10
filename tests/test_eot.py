from fakeyou.transcription.eot import looks_complete


def test_looks_complete_requires_four_words() -> None:
    assert not looks_complete("Rani Twin when")
    assert looks_complete("Rani Twin when does it")


def test_looks_complete_rejects_incomplete_tails() -> None:
    assert not looks_complete("Rani Twin when does the")
    assert not looks_complete("Rani Twin, when does the Orchid beta launch dan")
    assert looks_complete("Rani Twin, when does the Orchid beta launch?")
    assert looks_complete("Rani Twin, when does the Orchid beta launch")
