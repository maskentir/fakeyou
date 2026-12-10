import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, cast
from urllib.parse import parse_qs, urlparse

import pytest
import websockets
from pydantic import SecretStr
from websockets.exceptions import WebSocketException

from fakeyou.audio.audio import SpeechPipelineSettings, _default_speech_session
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import STTSettings
from fakeyou.diarization.diarize_client import transcribe_chunk
from fakeyou.foundation.transcript import TranscriptUpdate
from fakeyou.observability.diagnostics import Diagnostics
from fakeyou.observability.journal import Journal
from fakeyou.transcription.contract import (
    KeywordSource,
    SpeechSinks,
    SttConnectionLost,
    SttProviderRejected,
    TranscriptionError,
)
from fakeyou.transcription.deepgram import (
    DEEPGRAM_DEFAULT_MODEL,
    DEEPGRAM_DEFAULT_URL,
    DeepgramClient,
    DeepgramDeps,
    DeepgramOptions,
    connect_deepgram_socket,
)
from fakeyou.transcription.muse import MuseClient
from tests._error_support import message_pattern

FAST = DeepgramOptions(
    language="en",
    keepalive_idle_seconds=0.05,
    keepalive_chunk_seconds=0.02,
)


class RecordingJournal:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    def record(self, event: str, **fields: Any) -> None:
        self.events.append((event, fields))

    def names(self) -> list[str]:
        return [name for name, _ in self.events]

    def fields_of(self, event: str) -> dict[str, Any]:
        return next(fields for name, fields in self.events if name == event)


@dataclass
class FakeSocket:
    sent: list[str | bytes] = field(default_factory=list)
    alive: bool = True
    _incoming: asyncio.Queue[str | None] = field(default_factory=asyncio.Queue)

    async def send(self, message: str | bytes) -> None:
        if not self.alive:
            raise TranscriptionError("socket closed")
        self.sent.append(message)

    async def recv(self) -> str:
        item = await self._incoming.get()
        if item is None:
            raise TranscriptionError("socket closed")
        return item

    def __aiter__(self) -> AsyncIterator[str | bytes]:
        return self

    async def __anext__(self) -> str | bytes:
        item = await self._incoming.get()
        if item is None:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self.alive = False
        self._incoming.put_nowait(None)

    def push(self, message: dict[str, Any]) -> None:
        self._incoming.put_nowait(json.dumps(message))

    def end(self) -> None:
        self._incoming.put_nowait(None)

    def audio_sent(self) -> list[bytes]:
        return [item for item in self.sent if isinstance(item, bytes)]

    def text_sent(self) -> list[dict[str, Any]]:
        return [json.loads(item) for item in self.sent if isinstance(item, str)]


class Harness:
    def __init__(self, sockets: Sequence[FakeSocket], *, options: DeepgramOptions = FAST) -> None:
        self.sockets = list(sockets)
        self.urls: list[str] = []
        self.headers: list[dict[str, str]] = []
        self.finals: list[TranscriptUpdate] = []
        self.interims: list[TranscriptUpdate] = []
        self.lost: list[TranscriptionError] = []
        self.journal = RecordingJournal()
        self.client = DeepgramClient(
            api_key="dg-secret-key",
            options=options,
            sinks=SpeechSinks(
                on_update=self._final,
                on_interim=self._interim,
                on_lost=self.lost.append,
            ),
            deps=DeepgramDeps(journal=cast(Journal, self.journal), open_socket=self._open),
        )

    async def _open(self, url: str, headers: dict[str, str]) -> FakeSocket:
        self.urls.append(url)
        self.headers.append(headers)
        return self.sockets.pop(0)

    async def _final(self, update: TranscriptUpdate) -> None:
        self.finals.append(update)

    async def _interim(self, update: TranscriptUpdate) -> None:
        self.interims.append(update)


async def _settle() -> None:
    await asyncio.sleep(0.05)


def _results(
    text: str,
    *,
    is_final: bool,
    speech_final: bool = False,
    confidence: float = 0.99,
    speaker: int = 0,
) -> dict[str, Any]:
    words = [
        {
            "word": word,
            "start": index * 0.1,
            "end": index * 0.1 + 0.09,
            "confidence": confidence,
            "speaker": speaker,
        }
        for index, word in enumerate(text.split())
    ]
    return {
        "type": "Results",
        "is_final": is_final,
        "speech_final": speech_final,
        "channel": {
            "alternatives": [{"transcript": text, "confidence": confidence, "words": words}]
        },
    }


async def test_listen_url_asks_for_streaming_diarization_and_token_auth() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    await harness.client.close()

    parsed = urlparse(harness.urls[0])
    query = parse_qs(parsed.query)
    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == DEEPGRAM_DEFAULT_URL
    assert query["model"] == [DEEPGRAM_DEFAULT_MODEL]
    assert query["language"] == ["en"]
    assert query["encoding"] == ["linear16"]
    assert query["sample_rate"] == ["16000"]
    assert query["interim_results"] == ["true"]
    assert query["diarize"] == ["true"]
    assert query["endpointing"] == ["300"]
    assert "smart_format" not in query
    assert harness.headers[0] == {"Authorization": "Token dg-secret-key"}


async def test_indonesian_and_keyterms_reach_the_next_connection() -> None:
    first, second = FakeSocket(), FakeSocket()
    harness = Harness(
        [first, second],
        options=DeepgramOptions(language="id", keywords=KeywordSource(["Rani"])),
    )

    await harness.client.start()
    assert harness.client.update_keywords(["Ayu", "Budi"]) is True
    assert harness.client.update_keywords(["Ayu", "Budi"]) is False
    await harness.client.reconnect_when_idle()
    await harness.client.close()

    first_query = parse_qs(urlparse(harness.urls[0]).query)
    second_query = parse_qs(urlparse(harness.urls[1]).query)
    assert first_query["language"] == ["id"]
    assert first_query["keyterm"] == ["Rani"]
    assert second_query["keyterm"] == ["Rani", "Ayu", "Budi"]


async def test_final_segments_flush_as_one_utterance_on_speech_final() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push(_results("hello wor", is_final=False))
    socket.push(_results("hello world", is_final=True, confidence=0.98, speaker=0))
    socket.push(_results("again", is_final=True, speech_final=True, confidence=0.95, speaker=1))
    await _settle()
    await harness.client.close()

    assert [update.text for update in harness.interims] == ["hello wor"]
    assert len(harness.finals) == 1
    final = harness.finals[0]
    assert final.text == "hello world again"
    assert final.final is True
    assert final.language == "en"
    assert final.voice_clusters == ("speaker-0", "speaker-1")
    assert harness.journal.fields_of("stt_final_observed")["confidence"] == 0.98
    turn = harness.journal.fields_of("stt_turn_recorded")
    assert turn["interims"] == 1
    assert turn["first_interim_to_final_ms"] is not None


async def test_speaker_labels_are_scoped_after_the_first_session() -> None:
    first, second = FakeSocket(), FakeSocket()
    harness = Harness([first, second])

    await harness.client.start()
    first.push(_results("one", is_final=True, speech_final=True, speaker=0))
    await _settle()
    await harness.client.reconnect_when_idle()
    second.push(_results("two", is_final=True, speech_final=True, speaker=0))
    await _settle()
    await harness.client.close()

    assert harness.finals[0].voice_clusters == ("speaker-0",)
    assert harness.finals[1].voice_clusters == ("speaker-0@2",)


async def test_keepalive_and_close_stream_messages_reach_the_socket() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    await asyncio.sleep(0.2)
    await harness.client.close()

    sent = socket.text_sent()
    assert {"type": "KeepAlive"} in sent
    assert sent[-1] == {"type": "CloseStream"}
    assert "stt_keepalive_started" in harness.journal.names()


class _StatusError(WebSocketException):
    response: SimpleNamespace

    def __init__(self, status: int) -> None:
        super().__init__("http status")
        self.response = SimpleNamespace(status_code=status)


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (401, "unauthorized"),
        (402, "payment_required"),
        (429, "rate_limited"),
        (500, "rate_limited"),
    ],
)
async def test_connect_http_failure_maps_to_a_provider_rejection(
    status: int, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def failing_connect(*_args: Any, **_kwargs: Any) -> None:
        raise _StatusError(status)

    monkeypatch.setattr(websockets, "connect", failing_connect)

    with pytest.raises(SttProviderRejected) as caught:
        await connect_deepgram_socket("wss://example.invalid/listen", {"Authorization": "Token x"})

    assert caught.value.fault.kind == kind


def _discard_lost(_error: TranscriptionError) -> None:
    pass


async def _never(_update: TranscriptUpdate) -> None:
    raise AssertionError("sink must not be called")


async def test_recoverable_error_message_loses_the_socket() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push({"type": "Error", "description": "NET-0001: keepalive timeout"})
    await _settle()

    assert harness.client.socket_dead is True
    assert len(harness.lost) == 1
    assert isinstance(harness.lost[0], SttConnectionLost)
    await harness.client.close()


def test_unsupported_language_is_rejected_at_construction() -> None:
    with pytest.raises(ValueError, match="unsupported Deepgram language"):
        DeepgramClient(
            api_key="dg-secret-key",
            options=DeepgramOptions(language="fr"),
            sinks=SpeechSinks(on_update=_never, on_interim=_never, on_lost=_discard_lost),
        )


def test_options_from_settings_resolve_provider_defaults() -> None:
    defaulted = DeepgramOptions.from_settings(
        DEFAULT_SETTINGS, language="id", keywords=KeywordSource(), sample_rate=16000
    )
    explicit = DeepgramOptions.from_settings(
        STTSettings(
            provider="deepgram",
            api_key=SecretStr("dg-secret-key"),
            model="nova-2",
            url="wss://example.invalid/listen",
        ),
        language="en",
        keywords=KeywordSource(),
        sample_rate=16000,
    )

    assert defaulted.model == DEEPGRAM_DEFAULT_MODEL
    assert defaulted.url == DEEPGRAM_DEFAULT_URL
    assert explicit.model == "nova-2"
    assert explicit.url == "wss://example.invalid/listen"


DEFAULT_SETTINGS = STTSettings(provider="deepgram", api_key=SecretStr("dg-secret-key"))


def _sinks() -> SpeechSinks:
    return SpeechSinks(on_update=_never, on_interim=_never, on_lost=_discard_lost)


def test_factory_builds_deepgram_client_for_the_deepgram_provider() -> None:
    build = _default_speech_session(
        SpeechPipelineSettings(
            stt_settings=STTSettings(provider="deepgram", api_key=SecretStr("dg-secret-key")),
            speech_language="id",
        ),
        Diagnostics(),
    )

    session = build(_sinks())

    assert isinstance(session, DeepgramClient)


def test_factory_still_builds_muse_client_by_default() -> None:
    build = _default_speech_session(
        SpeechPipelineSettings(stt_settings=STTSettings(api_key=SecretStr("muse-secret"))),
        Diagnostics(),
    )

    session = build(_sinks())

    assert isinstance(session, MuseClient)


def test_offline_diarize_refuses_a_non_muse_provider() -> None:
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.CONFIG_INVALID)) as caught:
        transcribe_chunk(b"audio", STTSettings(provider="deepgram", api_key=SecretStr("dg")))

    assert caught.value.code is ErrorCode.CONFIG_INVALID


async def test_interim_after_a_final_segment_keeps_the_buffered_prefix() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push(_results("hello world", is_final=True, speaker=0))
    socket.push(_results("again now", is_final=False, speaker=1))
    await _settle()
    await harness.client.close()

    assert [update.text for update in harness.interims] == ["hello world again now"]


async def test_speech_final_on_an_interim_frame_flushes_the_utterance() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push(_results("hello world", is_final=True, speaker=0))
    socket.push(_results("again", is_final=False, speech_final=True, speaker=0))
    await _settle()
    await harness.client.close()

    assert [update.text for update in harness.finals] == ["hello world again"]


async def test_schema_error_frames_do_not_lose_the_socket() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push({"type": "Error", "variant": "SchemaError", "description": "unknown field"})
    socket.push(_results("still here", is_final=True, speech_final=True))
    await _settle()
    await harness.client.close()

    assert harness.client.socket_dead is False
    assert harness.lost == []
    assert [update.text for update in harness.finals] == ["still here"]
    assert harness.journal.fields_of("stt_message_skipped")["message_type"] == "SchemaError"


async def test_empty_final_segment_neither_journals_nor_emits() -> None:
    socket = FakeSocket()
    harness = Harness([socket])

    await harness.client.start()
    socket.push(_results("", is_final=True, speech_final=True))
    await _settle()
    await harness.client.close()

    assert harness.finals == []
    assert "stt_final_observed" not in harness.journal.names()
    assert "stt_turn_skipped" in harness.journal.names()


async def test_a_pause_after_a_complete_interim_emits_eager_once() -> None:
    from dataclasses import replace

    socket = FakeSocket()
    harness = Harness([socket], options=replace(FAST, eager_pause_seconds=0.05))

    await harness.client.start()
    socket.push(_results("Rani Twin, when does the beta launch?", is_final=False))
    await asyncio.sleep(0.15)

    eager = [update for update in harness.interims if update.eager_end]
    assert len(eager) == 1
    assert eager[0].text == "Rani Twin, when does the beta launch?"

    socket.push(_results("Rani Twin, when does the beta launch?", is_final=True, speech_final=True))
    await _settle()
    await harness.client.close()

    assert len([update for update in harness.interims if update.eager_end]) == 1
    assert harness.finals[0].final is True


async def test_flux_url_uses_v2_with_eager_thresholds() -> None:
    from dataclasses import replace

    socket = FakeSocket()
    harness = Harness([socket], options=replace(FAST, model="flux-general-en"))

    await harness.client.start()
    await harness.client.close()

    url = harness.urls[0]
    assert "/v2/listen" in url
    query = parse_qs(urlparse(url).query)
    assert query["model"] == ["flux-general-en"]
    assert query["eager_eot_threshold"] == ["0.4"]
    assert query["eot_threshold"] == ["0.7"]


async def test_flux_turn_info_maps_to_interim_eager_and_final() -> None:
    from dataclasses import replace

    socket = FakeSocket()
    harness = Harness([socket], options=replace(FAST, model="flux-general-en"))

    def turn_info(event: str, transcript: str) -> dict[str, Any]:
        return {
            "type": "TurnInfo",
            "event": event,
            "turn_index": 0,
            "transcript": transcript,
            "words": [],
            "end_of_turn_confidence": 0.5,
        }

    await harness.client.start()
    socket.push(turn_info("StartOfTurn", "Rani Twin, when does the beta"))
    socket.push(turn_info("Update", "Rani Twin, when does the beta launch?"))
    socket.push(turn_info("EagerEndOfTurn", "Rani Twin, when does the beta launch?"))
    socket.push(turn_info("EndOfTurn", "Rani Twin, when does the beta launch?"))
    await _settle()
    await harness.client.close()

    assert [update.text for update in harness.interims] == [
        "Rani Twin, when does the beta",
        "Rani Twin, when does the beta launch?",
        "Rani Twin, when does the beta launch?",
    ]
    assert [update.eager_end for update in harness.interims] == [False, False, True]
    assert [update.text for update in harness.finals] == [
        "Rani Twin, when does the beta launch?"
    ]
    assert harness.finals[0].final is True


def test_flux_english_model_rejects_indonesian() -> None:
    with pytest.raises(ValueError, match="flux"):
        DeepgramClient(
            api_key="dg-secret-key",
            options=DeepgramOptions(model="flux-general-en", language="id"),
            sinks=SpeechSinks(on_update=_never, on_interim=_never, on_lost=_discard_lost),
        )
