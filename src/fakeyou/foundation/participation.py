import re
from collections.abc import Sequence
from dataclasses import dataclass

_TOKEN = re.compile(r"[^\W_]+")
_VOCATIVE_FOLLOW = ",.!?;:"


@dataclass(frozen=True, slots=True)
class ParticipationContext:
    addressed: bool
    others_speaking: bool = False
    vocative: bool | None = None


def normalize_name(name: str) -> str:
    return "".join(char for char in name.casefold() if char.isalnum())


@dataclass(frozen=True, slots=True)
class TwinIdentity:
    roster_name: str
    display_name: str | None = None
    owner_names: tuple[str, ...] = ()
    wake_phrases: tuple[str, ...] = ()

    @property
    def twin_names(self) -> tuple[str, ...]:
        seen: dict[str, str] = {}
        for name in (*self.wake_phrases, self.roster_name, self.display_name):
            if name and (key := normalize_name(name)):
                seen.setdefault(key, name.strip())
        return tuple(seen.values())

    @property
    def diverges(self) -> bool:
        return self.display_name is not None and normalize_name(self.roster_name) != normalize_name(
            self.display_name
        )


def _tokens(folded: str) -> list[tuple[str, int, int]]:
    return [(match.group(), match.start(), match.end()) for match in _TOKEN.finditer(folded)]


def _match_at(tokens: Sequence[tuple[str, int, int]], squashed: str, position: int) -> int | None:
    joined = ""
    for index in range(position, len(tokens)):
        joined += tokens[index][0]
        if joined == squashed:
            return tokens[index][2]
        if not squashed.startswith(joined):
            return None
    return None


def mentions_whole_phrase(text: str, phrase: str) -> bool:
    squashed = normalize_name(phrase)
    if not squashed:
        return False
    tokens = _tokens(text.casefold())
    return any(_match_at(tokens, squashed, position) is not None for position in range(len(tokens)))


def is_vocative(text: str, aliases: Sequence[str]) -> bool:
    folded = text.strip().casefold()
    tokens = _tokens(folded)
    for alias in aliases:
        squashed = normalize_name(alias)
        if not squashed:
            continue
        start_end = _match_at(tokens, squashed, 0)
        if start_end is not None and (
            start_end == len(folded)
            or folded[start_end].isspace()
            or folded[start_end] in _VOCATIVE_FOLLOW
        ):
            return True
        end = _match_at(tokens, squashed, 1)
        if end is not None and (end == len(folded) or folded[end] in _VOCATIVE_FOLLOW):
            return True
    return False
