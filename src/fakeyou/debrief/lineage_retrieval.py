import hashlib
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Literal, Protocol

from fakeyou.debrief.lineage import comparison_window
from fakeyou.debrief.register import DecisionRecord, DecisionRegister

Retrieval = Literal["lexical", "embedding"]


class SimilarityIndex(Protocol):
    def similarity(self, first: str, second: str) -> float: ...


def retrieval_text(record: DecisionRecord) -> str:
    return " ".join([record.text, *(evidence.quote for evidence in record.evidence)])


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def tokens(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.casefold()))


class LexicalIndex:
    def __init__(self, texts: Sequence[str]) -> None:
        self._size = len(texts)
        self._frequency = Counter(token for text in texts for token in tokens(text))

    def _weight(self, token: str) -> float:
        return math.log(self._size / self._frequency[token]) if self._frequency[token] else 0.0

    def similarity(self, first: str, second: str) -> float:
        left, right = tokens(first), tokens(second)
        union = sum(self._weight(token) for token in left | right)
        return sum(self._weight(token) for token in left & right) / union if union else 0.0


class EmbeddingIndex:
    def __init__(self, vectors: Mapping[str, Sequence[float]]) -> None:
        self._vectors = vectors

    def _vector(self, text: str) -> Sequence[float]:
        vector = self._vectors.get(text_digest(text))
        if vector is None:
            raise ValueError("a claim has no stored embedding; rebuild the embeddings")
        return vector

    def similarity(self, first: str, second: str) -> float:
        return math.fsum(
            a * b for a, b in zip(self._vector(first), self._vector(second), strict=True)
        )


def rank_candidates(
    later: DecisionRecord, register: DecisionRegister, index: SimilarityIndex, top_k: int
) -> tuple[DecisionRecord, ...]:
    by_id = {record.record_id: record for record in register.records}
    ranked = sorted(
        comparison_window(later.scope, register),
        key=lambda record_id: (
            -index.similarity(retrieval_text(later), retrieval_text(by_id[record_id])),
            record_id,
        ),
    )[:top_k]
    return tuple(by_id[record_id] for record_id in ranked)
