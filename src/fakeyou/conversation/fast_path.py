import json
import re

from fakeyou.foundation.resources import read_package_text

_MARKERS = json.loads(read_package_text("conversation", "fast_path_markers.json"))
EVIDENCE_MARKERS = frozenset(_MARKERS["evidence_markers"]) | frozenset(
    _MARKERS["evidence_markers_id"]
)
EVIDENCE_MARKERS_ID = frozenset(_MARKERS["evidence_markers_id"])
STATE_QUESTION_MARKERS = frozenset(_MARKERS["state_question_markers"])
OWNER_CLAIM_MARKERS = frozenset(_MARKERS["owner_claim_markers"])
OWNER_CLAIM_STEMS_ID = frozenset(_MARKERS["owner_claim_stems_id"])

_WORDS = re.compile(r"[a-zà-ÿ]+")


def fast_path_speak(text: str, *, names_twin: bool, twin_speaking: bool) -> bool:
    if twin_speaking or not names_twin:
        return False
    lowered = text.lower().replace("'", "").replace("\u2018", "").replace("\u2019", "")
    words = _WORDS.findall(lowered)
    word_set = set(words)
    if word_set & EVIDENCE_MARKERS or word_set & OWNER_CLAIM_MARKERS:
        return False
    normalized = " ".join(words)
    if any(marker in normalized for marker in STATE_QUESTION_MARKERS):
        return False
    return not any(stem in normalized for stem in OWNER_CLAIM_STEMS_ID)
