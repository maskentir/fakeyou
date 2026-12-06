import json
import math
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import (
    LineageDataset,
    Partition,
    candidate_retrieval,
    load_dataset,
    load_embeddings,
    load_split,
    partition_claims,
    partition_pairs,
    resolve_pairs,
)
from evals._lineage_classifier import (
    ReplayProvider,
    load_plan,
    replay_report,
)
from evals._lineage_embeddings import missing
from fakeyou.debrief.lineage_retrieval import (
    EmbeddingIndex,
    Retrieval,
)

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(scope="module")
def dataset() -> LineageDataset:
    return load_dataset()


def test_every_claim_has_a_unit_embedding(dataset: LineageDataset) -> None:
    store = load_embeddings()

    assert missing(dataset, store) == ()
    for vector in store.vectors.values():
        assert len(vector) == store.dim
        assert math.isclose(math.fsum(value * value for value in vector), 1.0, abs_tol=1e-4)


def test_an_unknown_text_is_refused_rather_than_ranked_last() -> None:
    index = EmbeddingIndex(load_embeddings().vectors)

    with pytest.raises(ValueError, match="rebuild"):
        index.similarity("a claim nobody embedded", "another")


@pytest.mark.parametrize(
    ("partition", "retrieval", "expected"),
    [
        ("development", "lexical", (59, 54, 58)),
        ("development", "embedding", (59, 57, 59)),
        ("frozen_evaluation", "lexical", (43, 38, 42)),
        ("frozen_evaluation", "embedding", (43, 43, 43)),
    ],
)
def test_embedding_retrieval_finds_every_relationship_within_ten(
    dataset: LineageDataset, partition: Partition, retrieval: Retrieval, expected: tuple[int, ...]
) -> None:
    split = load_split()
    pairs = partition_pairs(split, resolve_pairs(dataset))[partition]
    result = candidate_retrieval(dataset, pairs, partition_claims(split, partition), retrieval)

    assert (result.eligible_pairs, result.hits[5], result.hits[10]) == expected


def test_only_the_end_to_end_plan_uses_embedding_retrieval_and_presented_scoring() -> None:
    plans = [
        *FIXTURES.glob("decision-lineage-pilot*.json"),
        FIXTURES / "decision-lineage-frozen.json",
    ]
    assert len(plans) == 7
    for path in plans:
        plan = load_plan(path)
        if path.stem == "decision-lineage-pilot-5":
            assert (plan.retrieval, plan.scoring) == ("embedding", "presented_pairs")
            continue
        assert (plan.retrieval, plan.scoring) == ("lexical", "all_pairs"), path.name


def rescored_frozen(**update: Any) -> Any:
    record = FIXTURES / "lineage-frozen-1"
    plan = load_plan(FIXTURES / "decision-lineage-frozen.json").model_copy(update=update)
    report = replay_report(
        load_dataset(record / "dataset.json"),
        plan,
        ReplayProvider.load(record / "cassette.jsonl"),
        split=load_split(record / "split.json"),
    )
    return json.loads(json.dumps(report))


def test_presented_pair_scoring_moves_retrieval_misses_to_their_own_gate() -> None:
    original = rescored_frozen()
    presented = rescored_frozen(scoring="presented_pairs")

    assert original["gate_failures"] == [
        "no_established_relationship recall 0.6 < 0.8",
        "abstention recall 0.700",
    ]
    assert presented["gate_failures"] == ["abstention recall 0.625"]
    assert presented["scoring"]["unpresented_pairs"] == [
        "pair-069",
        "pair-073",
        "pair-075",
        "pair-077",
        "pair-104",
        "pair-105",
        "pair-112",
    ]
    assert presented["scoring"]["relationship_retrieval_recall"] == pytest.approx(42 / 43)
    assert "scoring" not in original
