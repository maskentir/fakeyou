import json
import re

from fakeyou.foundation.resources import read_package_text

_MARKERS = json.loads(read_package_text("conversation", "fast_path_markers.json"))
EVIDENCE_MARKERS = frozenset(_MARKERS["evidence_markers"]) | frozenset(
    _MARKERS["evidence_markers_id"]
)
EVIDENCE_MARKERS_ID = frozenset(_MARKERS["evidence_markers_id"])

_WORDS = re.compile(r"[a-zà-ÿ]+")


def fast_path_speak(text: str, *, names_twin: bool, twin_speaking: bool) -> bool:
    if twin_speaking or not names_twin:
        return False
    return not (set(_WORDS.findall(text.lower())) & EVIDENCE_MARKERS)
