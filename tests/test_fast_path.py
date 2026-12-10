from fakeyou.conversation.fast_path import EVIDENCE_MARKERS_ID, fast_path_speak


def test_naming_without_evidence_markers_is_a_speak_candidate() -> None:
    assert fast_path_speak(
        "Rani Twin, when does the Orchid beta launch?", names_twin=True, twin_speaking=False
    )


def test_evidence_markers_defer_to_the_judge() -> None:
    assert not fast_path_speak(
        "Rani Twin, what color is my shirt?", names_twin=True, twin_speaking=False
    )
    assert not fast_path_speak(
        f"Rani Twin, {sorted(EVIDENCE_MARKERS_ID)[0]}", names_twin=True, twin_speaking=False
    )


def test_unnamed_or_twin_speaking_never_fast_paths() -> None:
    assert not fast_path_speak("Can you see my camera?", names_twin=False, twin_speaking=False)
    assert not fast_path_speak(
        "Rani Twin, when does the beta launch?", names_twin=True, twin_speaking=True
    )


def test_the_recorded_false_positive_shape_is_a_candidate() -> None:
    assert fast_path_speak("Okay, Rani. How about", names_twin=True, twin_speaking=False)
