import asyncio
import json
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import partial
from typing import Any, Protocol
from urllib.parse import urlencode

import websockets
from websockets.asyncio.client import ClientConnection
from websockets.exceptions import WebSocketException
from websockets.protocol import State

from fakeyou.config.settings import DEFAULTS, STTSettings
from fakeyou.foundation.invariants import CAPTURE_SAMPLE_RATE
from fakeyou.foundation.pcm import PCM16_SAMPLE_BYTES
from fakeyou.foundation.transcript import TranscriptUpdate
from fakeyou.observability.faults import ConsumerSink, FaultReporter, guard_consumer
from fakeyou.observability.journal import Journal
from fakeyou.transcription.contract import (
    KeywordSource,
    SpeechSinks,
    SttConnectionLost,
    SttProviderRejected,
    TranscriptionError,
    TranscriptSink,
    rejection_fault,
)
from fakeyou.transcription.eot import EAGER_PAUSE_SECONDS, looks_complete

DEEPGRAM_DEFAULT_URL = "wss://api.deepgram.com/v1/listen"
FLUX_DEFAULT_URL = "wss://api.deepgram.com/v2/listen"
FLUX_EVENTS = frozenset({"StartOfTurn", "Update", "EagerEndOfTurn", "TurnResumed", "EndOfTurn"})
FLUX_MULTI_LANGUAGES = frozenset({"en", "es", "fr", "de", "hi", "ru", "pt", "ja", "it", "nl"})
DEEPGRAM_DEFAULT_MODEL = "nova-3"
DEEPGRAM_MAX_BACKLOG_SECONDS = 4
DEEPGRAM_KEEPALIVE_MESSAGE_SECONDS = 5.0
HANDSHAKE_TIMEOUT_SECONDS = 10.0
KEEPALIVE_IDLE_SECONDS = 0.5
KEEPALIVE_CHUNK_SECONDS = 0.1
DEEPGRAM_LANGUAGES = frozenset({"en", "id"})
_RECOVERABLE_MARKERS = (
    "net-0001",
    "keepalive",
    "timed out",
    "timeout",
    "temporarily",
    "overloaded",
    "try again",
)


class DeepgramSocket(Protocol):
    @property
    def alive(self) -> bool: ...

    async def send(self, message: str | bytes) -> None: ...

    async def recv(self) -> str | bytes: ...

    def __aiter__(self) -> AsyncIterator[str | bytes]: ...

    async def close(self) -> None: ...


DeepgramSocketOpener = Callable[[str, dict[str, str]], Awaitable[DeepgramSocket]]


class _LiveSocket:
    def __init__(self, connection: ClientConnection) -> None:
        self._connection = connection

    @property
    def alive(self) -> bool:
        return self._connection.state is State.OPEN

    async def send(self, message: str | bytes) -> None:
        try:
            await self._connection.send(message)
        except (WebSocketException, OSError) as error:
            raise SttConnectionLost("Deepgram socket send failed") from error

    async def recv(self) -> str | bytes:
        try:
            return await self._connection.recv()
        except (WebSocketException, OSError) as error:
            raise SttConnectionLost("Deepgram socket receive failed") from error

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        return self._connection.__aiter__()

    async def close(self) -> None:
        try:
            await self._connection.close()
        except (WebSocketException, OSError) as error:
            raise SttConnectionLost("Deepgram socket close failed") from error


def _http_status(error: BaseException) -> int | None:
    status = getattr(getattr(error, "response", None), "status_code", None)
    return status if isinstance(status, int) else None


def _rejected_for_status(status: int) -> SttProviderRejected:
    if status == 402:
        return SttProviderRejected(rejection_fault("billing_error", "quota_exceeded"))
    if status == 429:
        return SttProviderRejected(rejection_fault("rate_limit_error", "http_429"))
    if status in (401, 403):
        return SttProviderRejected(rejection_fault("authentication_error", f"http_{status}"))
    if status >= 500:
        return SttProviderRejected(rejection_fault("rate_limit_error", f"http_{status}"))
    return SttProviderRejected(rejection_fault("provider_error", f"http_{status}"))


async def connect_deepgram_socket(url: str, headers: dict[str, str]) -> DeepgramSocket:
    try:
        connection = await websockets.connect(
            url, additional_headers=headers, open_timeout=HANDSHAKE_TIMEOUT_SECONDS
        )
    except (WebSocketException, OSError, TimeoutError) as error:
        status = _http_status(error)
        if status is not None:
            raise _rejected_for_status(status) from error
        raise TranscriptionError("Deepgram connection failed") from error
    return _LiveSocket(connection)


@dataclass(frozen=True, slots=True)
class DeepgramOptions:
    model: str = DEEPGRAM_DEFAULT_MODEL
    url: str = DEEPGRAM_DEFAULT_URL
    language: str = DEFAULTS.speech.language
    keywords: KeywordSource = field(default_factory=KeywordSource)
    sample_rate: int = CAPTURE_SAMPLE_RATE
    keepalive_idle_seconds: float = KEEPALIVE_IDLE_SECONDS
    keepalive_chunk_seconds: float = KEEPALIVE_CHUNK_SECONDS
    eager_pause_seconds: float = EAGER_PAUSE_SECONDS

    @classmethod
    def from_settings(
        cls, stt: STTSettings, *, language: str, keywords: KeywordSource, sample_rate: int
    ) -> "DeepgramOptions":
        return cls(
            model=stt.model if stt.model != DEFAULTS.stt.model else DEEPGRAM_DEFAULT_MODEL,
            url=str(stt.url) if str(stt.url) != str(DEFAULTS.stt.url) else DEEPGRAM_DEFAULT_URL,
            language=language,
            keywords=keywords,
            sample_rate=sample_rate,
        )


@dataclass(frozen=True, slots=True)
class DeepgramDeps:
    journal: Journal | None = None
    faults: FaultReporter | None = None
    open_socket: DeepgramSocketOpener = connect_deepgram_socket
    clock: Callable[[], float] = time.monotonic


@dataclass(slots=True)
class _Utterance:
    texts: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    interims: int = 0
    first_interim_at: float | None = None


class DeepgramClient:
    def __init__(
        self,
        *,
        api_key: str,
        options: DeepgramOptions,
        sinks: SpeechSinks,
        deps: DeepgramDeps | None = None,
    ) -> None:
        if options.language not in DEEPGRAM_LANGUAGES:
            raise ValueError(f"unsupported Deepgram language: {options.language}")
        if options.model == "flux-general-en" and options.language != "en":
            raise ValueError(f"flux-general-en only supports English, not {options.language}")
        if options.model == "flux-general-multi" and options.language not in FLUX_MULTI_LANGUAGES:
            raise ValueError(f"flux-general-multi does not support language: {options.language}")
        resolved = deps or DeepgramDeps()
        self._api_key = api_key
        self._options = options
        self._on_update = sinks.on_update
        self._on_interim = sinks.on_interim
        self._on_lost = sinks.on_lost
        self._journal = resolved.journal
        self._faults = resolved.faults
        self._open_socket = resolved.open_socket
        self._clock = resolved.clock
        self._bytes_per_second = options.sample_rate * PCM16_SAMPLE_BYTES
        self._outbox: deque[bytes] = deque()
        self._outbox_bytes = 0
        self._wake = asyncio.Event()
        self._session_ready = asyncio.Event()
        self._socket: DeepgramSocket | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._utterance: _Utterance | None = None
        self._eager_task: asyncio.Task[None] | None = None
        self._eager_utterance: _Utterance | None = None
        self._sessions = 0
        self._last_audio_at: float | None = None
        self._last_keepalive_at: float | None = None
        self._keepalive_active = False
        self._lost = False
        self._closed = False

    @property
    def ready(self) -> bool:
        return self._socket_ready()

    @property
    def session_ready(self) -> asyncio.Event:
        return self._session_ready

    @property
    def socket_dead(self) -> bool:
        return self._lost

    @property
    def buffered_seconds(self) -> float:
        return self._outbox_bytes / self._bytes_per_second

    def idle_seconds(self, now: float) -> float | None:
        if self._last_audio_at is None:
            return None
        return max(now - self._last_audio_at, 0.0)

    def session_expires_in(self, _now: float) -> float | None:
        return None

    async def start(self) -> None:
        if self._closed:
            raise TranscriptionError("Deepgram client is closed")
        if self._socket_ready():
            return
        socket = await self._open_socket(self._listen_url(), self._headers())
        self._socket = socket
        self._lost = False
        self._sessions += 1
        self._last_keepalive_at = None
        if self._last_audio_at is None:
            self._last_audio_at = self._clock()
        self._session_ready.set()
        self._tasks = [
            asyncio.create_task(self._receive(socket)),
            asyncio.create_task(self._send_loop()),
        ]

    def update_keywords(self, terms: Sequence[str]) -> bool:
        return self._options.keywords.update(terms)

    async def reconnect_when_idle(self) -> None:
        await self._drop_socket()
        try:
            await self.start()
        except BaseException:
            self._lost = True
            raise

    async def close(self) -> None:
        self._closed = True
        self._cancel_eager()
        await self._drop_socket()

    def send_audio(self, pcm: bytes) -> None:
        if not pcm:
            return
        self._last_audio_at = self._clock()
        self._keepalive_active = False
        self._outbox.append(pcm)
        self._outbox_bytes += len(pcm)
        self._trim_backlog()
        self._wake.set()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Token {self._api_key}"}

    def _listen_url(self) -> str:
        options = self._options
        if options.model.startswith("flux-"):
            return self._flux_url(options)
        params: list[tuple[str, str]] = [
            ("model", options.model),
            ("language", options.language),
            ("encoding", "linear16"),
            ("sample_rate", str(options.sample_rate)),
            ("channels", "1"),
            ("interim_results", "true"),
            ("diarize", "true"),
            ("punctuate", "true"),
            ("endpointing", "300"),
        ]
        params.extend(("keyterm", term) for term in options.keywords.terms)
        separator = "&" if "?" in options.url else "?"
        return f"{options.url}{separator}{urlencode(params)}"

    def _flux_url(self, options: DeepgramOptions) -> str:
        base = FLUX_DEFAULT_URL if options.url == DEEPGRAM_DEFAULT_URL else options.url
        params: list[tuple[str, str]] = [
            ("model", options.model),
            ("encoding", "linear16"),
            ("sample_rate", str(options.sample_rate)),
            ("eot_threshold", "0.7"),
            ("eager_eot_threshold", "0.4"),
            ("eot_timeout_ms", "6000"),
        ]
        if options.model == "flux-general-multi":
            params.append(("language_hint", options.language))
        params.extend(("keyterm", term) for term in options.keywords.terms)
        separator = "&" if "?" in base else "?"
        return f"{base}{separator}{urlencode(params)}"

    def _socket_ready(self) -> bool:
        socket = self._socket
        return socket is not None and socket.alive and self._session_ready.is_set()

    def _trim_backlog(self) -> None:
        limit = int(self._bytes_per_second * DEEPGRAM_MAX_BACKLOG_SECONDS)
        dropped = 0
        while self._outbox_bytes > limit and len(self._outbox) > 1:
            chunk = self._outbox.popleft()
            self._outbox_bytes -= len(chunk)
            dropped += len(chunk)
        if dropped and self._journal is not None:
            self._journal.record(
                "stt_audio_dropped",
                source="stt",
                dropped_ms=round(dropped * 1000 / self._bytes_per_second, 1),
                reason="backlog_limit",
            )

    async def _send_loop(self) -> None:
        options = self._options
        while True:
            if self._outbox and self._socket_ready():
                await self._send_next()
                continue
            try:
                await asyncio.wait_for(self._wake.wait(), options.keepalive_chunk_seconds)
            except TimeoutError:
                pass
            self._wake.clear()
            if self._socket_ready() and not self._outbox and self._keepalive_due():
                await self._send_keepalive()

    async def _send_next(self) -> None:
        socket = self._socket
        if socket is None:
            return
        chunk = self._outbox.popleft()
        self._outbox_bytes -= len(chunk)
        try:
            await socket.send(chunk)
        except TranscriptionError as error:
            self._lose(error)
            return

    def _keepalive_due(self) -> bool:
        if self._last_audio_at is None:
            return False
        idle = self._clock() - self._last_audio_at
        if idle < self._options.keepalive_idle_seconds:
            return False
        if not self._keepalive_active:
            self._keepalive_active = True
            if self._journal is not None:
                self._journal.record(
                    "stt_keepalive_started", source="stt", idle_ms=round(idle * 1000, 1)
                )
        return True

    async def _send_keepalive(self) -> None:
        socket = self._socket
        if socket is None:
            return
        now = self._clock()
        if (
            self._last_keepalive_at is not None
            and now - self._last_keepalive_at < DEEPGRAM_KEEPALIVE_MESSAGE_SECONDS
        ):
            return
        try:
            await socket.send(json.dumps({"type": "KeepAlive"}))
        except TranscriptionError as error:
            self._lose(error)
            return
        self._last_keepalive_at = now

    async def _receive(self, socket: DeepgramSocket) -> None:
        try:
            async for raw in socket:
                if isinstance(raw, bytes):
                    continue
                await self._handle(raw)
        except TranscriptionError as error:
            if socket is self._socket:
                self._lose(error)
            return
        except (WebSocketException, OSError):
            if socket is self._socket:
                self._lose(SttConnectionLost("Deepgram socket closed unexpectedly"))
            return
        if socket is self._socket and not self._closed:
            self._lose(SttConnectionLost("Deepgram closed the session"))

    def _lose(self, error: TranscriptionError) -> None:
        if self._lost or self._closed:
            return
        self._lost = True
        self._session_ready.clear()
        self._socket = None
        for task in self._tasks:
            if task is not asyncio.current_task():
                task.cancel()
        self._tasks = []
        if self._journal is not None:
            self._journal.record("stt_socket_failed", source="stt", reason=str(error))
        if self._on_lost is not None:
            self._on_lost(error)

    async def _drop_socket(self) -> None:
        socket, self._socket = self._socket, None
        self._session_ready.clear()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if socket is not None:
            if socket.alive:
                try:
                    await socket.send(json.dumps({"type": "CloseStream"}))
                except TranscriptionError:
                    pass
            await _close_quietly(socket)
        self._utterance = None

    async def _handle(self, raw: str) -> None:
        message = _decode(raw)
        if not isinstance(message, dict):
            self._note("stt_message_dropped")
            return
        kind = message.get("type")
        if kind == "TurnInfo" or str(message.get("event") or "") in FLUX_EVENTS:
            await self._on_turn_info(message)
        elif kind == "Results":
            await self._on_results(message)
        elif kind == "Error":
            if str(message.get("variant") or "") == "SchemaError":
                self._note("stt_message_skipped", message_type="SchemaError")
                return
            code = str(message.get("code") or "")
            detail = str(message.get("description") or message.get("message") or code or "unknown")
            if _is_recoverable(code, detail):
                raise SttConnectionLost(f"Deepgram error: {detail}")
            raise TranscriptionError(f"Deepgram error: {detail}")
        elif kind == "UtteranceEnd":
            await self._flush_utterance()
        elif kind == "Metadata":
            return
        else:
            self._note("stt_message_skipped", message_type=str(kind))

    async def _on_turn_info(self, message: dict[str, Any]) -> None:
        event = str(message.get("event") or "")
        transcript = str(message.get("transcript") or "").strip()
        if event == "StartOfTurn":
            self._utterance = _Utterance()
        utterance = self._utterance
        if utterance is None:
            utterance = _Utterance()
            self._utterance = utterance
        if event == "EndOfTurn":
            if transcript:
                utterance.texts = [transcript]
            confidence = _flux_confidence(message.get("words"))
            if confidence is not None:
                self._note("stt_final_observed", confidence=confidence)
            await self._flush_utterance()
            return
        if not transcript:
            return
        if utterance.first_interim_at is None:
            utterance.first_interim_at = self._clock()
        utterance.interims += 1
        await self._deliver_interim(transcript, eager=event == "EagerEndOfTurn")

    async def _on_results(self, message: dict[str, Any]) -> None:
        alternative = _first_alternative(message)
        if alternative is None:
            self._note("stt_message_dropped")
            return
        text = str(alternative.get("transcript") or "").strip()
        utterance = self._utterance
        if utterance is None:
            utterance = _Utterance()
            self._utterance = utterance
        if bool(message.get("is_final")):
            await self._on_final_segment(message, alternative, utterance)
            return
        if bool(message.get("speech_final")):
            await self._on_final_segment(message, alternative, utterance)
            return
        if not text:
            return
        if utterance.first_interim_at is None:
            utterance.first_interim_at = self._clock()
        utterance.interims += 1
        if self._on_interim is not None:
            interim_text = " ".join([*utterance.texts, text]).strip()
            await self._deliver_interim(interim_text)
            self._arm_eager(utterance, interim_text)

    async def _on_final_segment(
        self, message: dict[str, Any], alternative: dict[str, Any], utterance: _Utterance
    ) -> None:
        text = str(alternative.get("transcript") or "").strip()
        if text:
            self._note("stt_final_observed", confidence=_confidence(alternative))
            utterance.texts.append(text)
            for label in _word_labels(alternative):
                if label not in utterance.labels:
                    utterance.labels.append(label)
        if bool(message.get("speech_final")):
            await self._flush_utterance()

    async def _deliver_interim(self, text: str, *, eager: bool = False) -> None:
        if self._on_interim is None:
            return
        await self._deliver(
            self._on_interim,
            TranscriptUpdate(text=text, final=False, eager_end=eager, timestamp=_now()),
        )

    def _arm_eager(self, utterance: _Utterance, text: str) -> None:
        self._cancel_eager()
        self._eager_utterance = utterance
        self._eager_task = asyncio.create_task(self._fire_eager(utterance, text))

    def _cancel_eager(self) -> None:
        task, self._eager_task = self._eager_task, None
        self._eager_utterance = None
        if task is not None:
            task.cancel()

    async def _fire_eager(self, utterance: _Utterance, text: str) -> None:
        await asyncio.sleep(self._options.eager_pause_seconds)
        if self._utterance is utterance and looks_complete(text):
            await self._deliver_interim(text, eager=True)

    async def _flush_utterance(self) -> None:
        self._cancel_eager()
        utterance, self._utterance = self._utterance, None
        if utterance is None:
            return
        self._record_utterance(utterance)
        text = " ".join(utterance.texts).strip()
        if not text:
            self._note("stt_turn_skipped")
            return
        await self._emit_final(text, self._scoped(tuple(utterance.labels)))

    def _scoped(self, labels: tuple[str, ...]) -> tuple[str, ...]:
        if self._sessions <= 1:
            return labels
        return tuple(f"{label}@{self._sessions}" for label in labels)

    def _record_utterance(self, utterance: _Utterance) -> None:
        if self._journal is None:
            return
        first = utterance.first_interim_at
        self._journal.record(
            "stt_turn_recorded",
            source="stt",
            interims=utterance.interims,
            first_interim_to_final_ms=(
                round((self._clock() - first) * 1000.0, 1) if first is not None else None
            ),
        )

    async def _emit_final(self, text: str, voice_clusters: tuple[str, ...]) -> None:
        await self._deliver(
            self._on_update,
            TranscriptUpdate(
                text=text,
                final=True,
                timestamp=_now(),
                language=self._options.language,
                voice_clusters=voice_clusters,
            ),
        )

    async def _deliver(self, sink: TranscriptSink, update: TranscriptUpdate) -> None:
        await guard_consumer(
            partial(sink, update),
            sink=ConsumerSink(self._faults, self._journal),
            source="stt",
            detail="transcript_consumer",
        )

    def _note(self, event: str, **fields: Any) -> None:
        if self._journal is not None:
            self._journal.record(event, source="stt", **fields)


def _flux_confidence(words: Any) -> float | None:
    if not isinstance(words, list) or not words:
        return None
    values = [
        float(word["confidence"])
        for word in words
        if isinstance(word, dict) and isinstance(word.get("confidence"), (int, float))
    ]
    return sum(values) / len(values) if values else None


def _first_alternative(message: dict[str, Any]) -> dict[str, Any] | None:
    channel = message.get("channel")
    if not isinstance(channel, dict):
        return None
    alternatives = channel.get("alternatives")
    if not isinstance(alternatives, list) or not alternatives:
        return None
    first = alternatives[0]
    return first if isinstance(first, dict) else None


def _word_labels(alternative: dict[str, Any]) -> list[str]:
    words = alternative.get("words")
    if not isinstance(words, list):
        return []
    labels: list[str] = []
    for word in words:
        if not isinstance(word, dict):
            continue
        speaker = word.get("speaker")
        if isinstance(speaker, int):
            label = f"speaker-{speaker}"
            if label not in labels:
                labels.append(label)
    return labels


def _confidence(alternative: dict[str, Any]) -> float:
    raw = alternative.get("confidence")
    if isinstance(raw, (int, float)):
        return round(float(raw), 4)
    return 0.0


def _is_recoverable(code: str, message: str) -> bool:
    lowered = f"{code} {message}".lower()
    return any(marker in lowered for marker in _RECOVERABLE_MARKERS)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _decode(raw: str | bytes) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None


async def _close_quietly(socket: DeepgramSocket) -> None:
    try:
        await socket.close()
    except TranscriptionError:
        pass
