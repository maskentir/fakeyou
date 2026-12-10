INCOMPLETE_TAIL_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "with",
        "is",
        "are",
        "was",
        "were",
        "does",
        "do",
        "did",
        "yang",
        "dan",
        "atau",
        "tetapi",
        "di",
        "ke",
        "dari",
        "untuk",
        "dengan",
        "adalah",
        "ini",
        "itu",
    }
)

EAGER_PAUSE_SECONDS = 0.35


def looks_complete(text: str) -> bool:
    words = text.split()
    if len(words) < 4:
        return False
    tail = words[-1].strip(".,!?;:\"'()[]").lower()
    return tail not in INCOMPLETE_TAIL_WORDS
