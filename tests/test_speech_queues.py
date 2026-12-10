import asyncio
from typing import Any

import pytest

from fakeyou.observability.provider_faults import ProviderFault
from fakeyou.speech.websocket import (
    SENTENCE_CHUNK_BOUND,
    SentenceAudio,
    SocketDialect,
    SpeechConnection,
    SpeechSocket,
)


async def test_sentence_audio_detaches_instead_of_growing_past_the_bound() -> None:
    audio = SentenceAudio()

    for _ in range(SENTENCE_CHUNK_BOUND + 5):
        audio.feed(b"chunk")

    assert audio.detached is True
    received = [chunk async for chunk in audio.pcm()]
    assert 0 < len(received) <= SENTENCE_CHUNK_BOUND


class FakeContext:
    context_id: str = "ctx"
    closed: bool = False
    socket: SpeechSocket | None = None

    def receive(self, message: dict[str, Any]) -> None:
        del message

    def lose(self, fault: ProviderFault) -> None:
        del fault


async def test_the_speech_outbox_is_bounded_and_fails_visibly() -> None:
    async def opener() -> SpeechSocket:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    dialect = SocketDialect(
        context_of=lambda _message: None,
        socket_fault=lambda _message: None,
    )
    connection = SpeechConnection(opener, dialect)
    context = FakeContext()

    for _ in range(64):
        connection.send(context, {"text": "x"})
    with pytest.raises(asyncio.QueueFull):
        connection.send(context, {"text": "x"})
    await connection.close()


async def test_control_messages_never_raise_on_a_full_outbox() -> None:
    async def opener() -> SpeechSocket:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    dialect = SocketDialect(
        context_of=lambda _message: None,
        socket_fault=lambda _message: None,
    )
    connection = SpeechConnection(opener, dialect)
    context = FakeContext()

    for _ in range(64):
        connection.send(context, {"text": "x"})
    connection.control(context, {"control": "cancel"})

    await connection.close()
