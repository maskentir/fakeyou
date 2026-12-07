from collections.abc import Mapping
from enum import StrEnum

ENV_PREFIX = "FAKEYOU_"
NESTED_DELIMITER = "__"


class ConfigKey(StrEnum):
    DATABASE_URL = "FAKEYOU_DATABASE__URL"
    COMPOSE_WORKER_SESSIONS_MEM_LIMIT = "FAKEYOU_COMPOSE_WORKER_SESSIONS_MEM_LIMIT"
    COMPOSE_WORKER_SESSIONS_CPUS = "FAKEYOU_COMPOSE_WORKER_SESSIONS_CPUS"
    COMPOSE_WORKER_INGESTION_MEM_LIMIT = "FAKEYOU_COMPOSE_WORKER_INGESTION_MEM_LIMIT"
    COMPOSE_WORKER_INGESTION_CPUS = "FAKEYOU_COMPOSE_WORKER_INGESTION_CPUS"
    COMPOSE_WORKER_DEBRIEF_MEM_LIMIT = "FAKEYOU_COMPOSE_WORKER_DEBRIEF_MEM_LIMIT"
    COMPOSE_WORKER_DEBRIEF_CPUS = "FAKEYOU_COMPOSE_WORKER_DEBRIEF_CPUS"
    COMPOSE_WORKER_REEMBED_MEM_LIMIT = "FAKEYOU_COMPOSE_WORKER_REEMBED_MEM_LIMIT"
    COMPOSE_WORKER_REEMBED_CPUS = "FAKEYOU_COMPOSE_WORKER_REEMBED_CPUS"
    COMPOSE_WORKER_LINEAGE_MEM_LIMIT = "FAKEYOU_COMPOSE_WORKER_LINEAGE_MEM_LIMIT"
    COMPOSE_WORKER_LINEAGE_CPUS = "FAKEYOU_COMPOSE_WORKER_LINEAGE_CPUS"
    COMPOSE_EMBEDDINGS_IMAGE = "FAKEYOU_COMPOSE_EMBEDDINGS_IMAGE"
    COMPOSE_EMBEDDINGS_MODEL_ID = "FAKEYOU_COMPOSE_EMBEDDINGS_MODEL_ID"
    COMPOSE_EMBEDDINGS_REVISION = "FAKEYOU_COMPOSE_EMBEDDINGS_REVISION"
    COMPOSE_EMBEDDINGS_BASE_URL = "FAKEYOU_COMPOSE_EMBEDDINGS_BASE_URL"
    COMPOSE_NEO4J_URI = "FAKEYOU_COMPOSE_NEO4J_URI"
    REPLY_API_KEY = "FAKEYOU_REPLY__API_KEY"
    REPLY_FALLBACK_API_KEY = "FAKEYOU_REPLY_FALLBACK__API_KEY"
    REPLY_STRONG_API_KEY = "FAKEYOU_REPLY_STRONG__API_KEY"
    DEBRIEF_API_KEY = "FAKEYOU_DEBRIEF__API_KEY"
    STT_API_KEY = "FAKEYOU_STT__API_KEY"
    TTS_API_KEY = "FAKEYOU_TTS__API_KEY"
    TTS_FALLBACK_API_KEY = "FAKEYOU_TTS_FALLBACK__API_KEY"
    PERCEPTION_BASE_URL = "FAKEYOU_PERCEPTION__INTERPRETER__BASE_URL"
    PERCEPTION_API_KEY = "FAKEYOU_PERCEPTION__INTERPRETER__API_KEY"
    MEMORY_STORE_PASSWORD = "FAKEYOU_MEMORY__STORE__PASSWORD"
    MEMORY_LLM_API_KEY = "FAKEYOU_MEMORY__LLM__API_KEY"
    MEMORY_EMBEDDER_API_KEY = "FAKEYOU_MEMORY__EMBEDDER__API_KEY"
    MEMORY_EMBEDDER_DIM = "FAKEYOU_MEMORY__EMBEDDER__DIM"
    TURN_JUDGE_API_KEY = "FAKEYOU_TURN_JUDGE__MODEL__API_KEY"
    TRANSPORT_REDIS_URL = "FAKEYOU_TRANSPORT__REDIS__URL"
    VOICEPRINT_MODEL_PATH = "FAKEYOU_IDENTITY__VOICEPRINT_MODEL_PATH"
    VOICEPRINT_CALIBRATION_PATH = "FAKEYOU_IDENTITY__VOICEPRINT_CALIBRATION_PATH"


COMPOSE_ONLY_KEYS = frozenset(
    {
        ConfigKey.COMPOSE_WORKER_SESSIONS_MEM_LIMIT,
        ConfigKey.COMPOSE_WORKER_SESSIONS_CPUS,
        ConfigKey.COMPOSE_WORKER_INGESTION_MEM_LIMIT,
        ConfigKey.COMPOSE_WORKER_INGESTION_CPUS,
        ConfigKey.COMPOSE_WORKER_DEBRIEF_MEM_LIMIT,
        ConfigKey.COMPOSE_WORKER_DEBRIEF_CPUS,
        ConfigKey.COMPOSE_WORKER_REEMBED_MEM_LIMIT,
        ConfigKey.COMPOSE_WORKER_REEMBED_CPUS,
        ConfigKey.COMPOSE_WORKER_LINEAGE_MEM_LIMIT,
        ConfigKey.COMPOSE_WORKER_LINEAGE_CPUS,
        ConfigKey.COMPOSE_EMBEDDINGS_IMAGE,
        ConfigKey.COMPOSE_EMBEDDINGS_MODEL_ID,
        ConfigKey.COMPOSE_EMBEDDINGS_REVISION,
        ConfigKey.COMPOSE_EMBEDDINGS_BASE_URL,
        ConfigKey.COMPOSE_NEO4J_URI,
    }
)


class ClientKey(StrEnum):
    API_URL = "FAKEYOU_API_URL"
    API_TOKEN = "FAKEYOU_API_TOKEN"


PROVIDER_ROLES: tuple[str, ...] = (
    "reply",
    "reply_fallback",
    "reply_strong",
    "debrief",
    "stt",
    "tts",
    "tts_fallback",
    "memory_llm",
    "memory_embedder",
    "turn_judge",
    "perception",
)

ROLE_ATTRIBUTE_PATH: Mapping[str, str] = {
    "reply": "reply",
    "reply_fallback": "reply_fallback",
    "reply_strong": "reply_strong",
    "debrief": "debrief",
    "stt": "stt",
    "tts": "tts",
    "tts_fallback": "tts_fallback",
    "memory_llm": "memory.llm",
    "memory_embedder": "memory.embedder",
    "turn_judge": "turn_judge.model",
    "perception": "perception.interpreter",
}

API_KEY_OF_ROLE: Mapping[str, ConfigKey] = {
    "reply": ConfigKey.REPLY_API_KEY,
    "reply_fallback": ConfigKey.REPLY_FALLBACK_API_KEY,
    "reply_strong": ConfigKey.REPLY_STRONG_API_KEY,
    "debrief": ConfigKey.DEBRIEF_API_KEY,
    "stt": ConfigKey.STT_API_KEY,
    "tts": ConfigKey.TTS_API_KEY,
    "tts_fallback": ConfigKey.TTS_FALLBACK_API_KEY,
    "memory_llm": ConfigKey.MEMORY_LLM_API_KEY,
    "memory_embedder": ConfigKey.MEMORY_EMBEDDER_API_KEY,
    "turn_judge": ConfigKey.TURN_JUDGE_API_KEY,
    "perception": ConfigKey.PERCEPTION_API_KEY,
}

ROLE_HEADER_SUFFIX: Mapping[str, str] = {
    "reply": "Reply",
    "reply_fallback": "Reply-Fallback",
    "reply_strong": "Reply-Strong",
    "debrief": "Debrief",
    "stt": "Stt",
    "tts": "Tts",
    "tts_fallback": "Tts-Fallback",
    "memory_llm": "Memory-Llm",
    "memory_embedder": "Memory-Embedder",
    "turn_judge": "Turn-Judge",
    "perception": "Perception",
}
