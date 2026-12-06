import json
from collections.abc import Sequence
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage
from openai import AsyncOpenAI

from fakeyou.catalog.config import ConfigKey
from fakeyou.config.settings import Settings, require_secret
from fakeyou.debrief.approval_backfill import ApprovalRequest, approval_schema
from fakeyou.debrief.decision_answers import AnswerPorts, AnswerRequest, answer_schema
from fakeyou.debrief.lineage_classifier import (
    PROMPT_VERSION,
    ClassifierRequest,
    response_schema,
)
from fakeyou.debrief.lineage_suggest import VALIDATOR, LineagePorts
from fakeyou.debrief.lineage_suggestions import ClassifierIdentity
from fakeyou.orchestration.providers import create_debrief_chat_model

EMBEDDING_BATCH = 32


def messages(request: ClassifierRequest | ApprovalRequest | AnswerRequest) -> list[BaseMessage]:
    return [SystemMessage(request.system_prompt), HumanMessage(request.model_dump_json())]


async def _structured(
    model: BaseChatModel,
    request: ClassifierRequest | ApprovalRequest | AnswerRequest,
    schema: dict[str, Any],
) -> str:
    structured = model.with_structured_output(schema, method="json_schema", include_raw=True)
    result = await structured.ainvoke(messages(request))
    parsed = result.get("parsed") if isinstance(result, dict) else None
    return json.dumps(parsed) if isinstance(parsed, dict) else ""


class ChatLineageModel:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model

    async def classify(self, request: ClassifierRequest) -> str:
        return await _structured(self._model, request, response_schema(request))


class ChatApprovalModel:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model

    async def assess(self, request: ApprovalRequest) -> str:
        return await _structured(self._model, request, approval_schema(request))


class ChatAnswerModel:
    def __init__(self, model: BaseChatModel) -> None:
        self._model = model

    async def answer(self, request: AnswerRequest) -> str:
        return await _structured(self._model, request, answer_schema(request))


class OpenAITextEmbedder:
    def __init__(self, client: AsyncOpenAI, model: str) -> None:
        self._client = client
        self._model = model

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for start in range(0, len(texts), EMBEDDING_BATCH):
            batch = list(texts[start : start + EMBEDDING_BATCH])
            response = await self._client.embeddings.create(model=self._model, input=batch)
            vectors.extend(item.embedding for item in response.data)
        return vectors


def memory_text_embedder(settings: Settings) -> OpenAITextEmbedder:
    embedder = settings.memory.embedder
    client = AsyncOpenAI(
        base_url=str(embedder.resolved_base_url),
        api_key=require_secret(embedder.api_key, ConfigKey.MEMORY_EMBEDDER_API_KEY),
        timeout=embedder.timeout_seconds,
        max_retries=embedder.max_retries,
    )
    return OpenAITextEmbedder(client, embedder.model)


def lineage_ports(settings: Settings) -> LineagePorts:
    role = settings.debrief or settings.reply
    return LineagePorts(
        model=ChatLineageModel(create_debrief_chat_model(settings)),
        embedder=memory_text_embedder(settings),
        classifier=ClassifierIdentity(
            provider=role.provider,
            model=role.model,
            prompt_version=PROMPT_VERSION,
            validator_version=VALIDATOR,
            retrieval="embedding",
        ),
        max_calls=settings.lineage.max_calls_per_meeting,
    )


def approval_model(settings: Settings) -> ChatApprovalModel:
    return ChatApprovalModel(create_debrief_chat_model(settings))


def answer_ports(settings: Settings) -> AnswerPorts:
    return AnswerPorts(
        model=ChatAnswerModel(create_debrief_chat_model(settings)),
        embedder=memory_text_embedder(settings),
    )
