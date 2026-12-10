import json

from fakeyou.foundation.resources import read_package_text

INCOMPLETE_TAIL_WORDS = frozenset(
    json.loads(read_package_text("transcription", "eot_tails.json"))["incomplete_tail_words"]
)

EAGER_PAUSE_SECONDS = 0.35


def looks_complete(text: str) -> bool:
    words = text.split()
    if len(words) < 4:
        return False
    tail = words[-1].strip(".,!?;:\"'()[]").lower()
    return tail not in INCOMPLETE_TAIL_WORDS
