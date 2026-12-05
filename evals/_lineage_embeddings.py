import argparse
import json
import math
import sys
from collections.abc import Sequence
from pathlib import Path

from openai import OpenAI

from evals._decision_lineage import (
    EMBEDDINGS,
    FIXTURE,
    EmbeddingStore,
    LineageDataset,
    dataset_register,
    load_dataset,
    retrieval_text,
    text_digest,
)
from fakeyou.catalog.config import ConfigKey
from fakeyou.config.settings import Settings, require_secret

BATCH = 32


def claim_texts(dataset: LineageDataset) -> tuple[str, ...]:
    return tuple(sorted({retrieval_text(record) for record in dataset_register(dataset).records}))


def unit(vector: Sequence[float]) -> tuple[float, ...]:
    norm = math.sqrt(math.fsum(value * value for value in vector))
    return tuple(round(value / norm, 6) for value in vector)


def build(texts: Sequence[str], settings: Settings) -> EmbeddingStore:
    embedder = settings.memory.embedder
    client = OpenAI(
        base_url=str(embedder.resolved_base_url),
        api_key=require_secret(embedder.api_key, ConfigKey.MEMORY_EMBEDDER_API_KEY),
        timeout=embedder.timeout_seconds,
        max_retries=embedder.max_retries,
    )
    vectors: dict[str, tuple[float, ...]] = {}
    for start in range(0, len(texts), BATCH):
        batch = texts[start : start + BATCH]
        response = client.embeddings.create(model=embedder.model, input=list(batch))
        for text, item in zip(batch, response.data, strict=True):
            vectors[text_digest(text)] = unit(item.embedding)
    return EmbeddingStore(model=embedder.model, dim=embedder.dim, vectors=vectors)


def missing(dataset: LineageDataset, store: EmbeddingStore) -> tuple[str, ...]:
    return tuple(text for text in claim_texts(dataset) if text_digest(text) not in store.vectors)


def _build_command(arguments: argparse.Namespace) -> int:
    store = build(claim_texts(load_dataset(arguments.dataset)), Settings())
    arguments.out.write_text(store.model_dump_json() + "\n", encoding="utf-8")
    sys.stdout.write(json.dumps({"model": store.model, "vectors": len(store.vectors)}) + "\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m evals._lineage_embeddings",
        description="Embed every benchmark claim with the configured memory embedder",
    )
    parser.add_argument("--dataset", type=Path, default=FIXTURE)
    parser.add_argument("--out", type=Path, default=EMBEDDINGS)
    parser.set_defaults(run=_build_command)
    arguments = parser.parse_args(argv)
    return int(arguments.run(arguments))


if __name__ == "__main__":
    raise SystemExit(main())
