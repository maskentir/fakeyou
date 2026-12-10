import asyncio
from types import SimpleNamespace

import pytest

from fakeyou.speech.websocket import (
    SENTENCE_CHUNK_BOUND,
    SentenceAudio,
    SocketDialect,
    SpeechConnection,
)


async def test_sentence_audio_detaches_instead_of_growing_past_the_bound() -> None:
    audio = SentenceAudio()

    for _ in range(SENTENCE_CHUNK_BOUND + 5):
        audio.feed(b"chunk")

    assert audio.detached is True
    received = [chunk async for chunk in audio.pcm()]
    assert 0 < len(received) <= SENTENCE_CHUNK_BOUND


async def test_the_speech_outbox_is_bounded_and_fails_visibly() -> None:
    async def opener() -> None:
        await asyncio.Event().wait()

    dialect = SocketDialect(
        context_of=lambda _message: None,
        socket_fault=lambda _message: None,
    )
    connection = SpeechConnection(opener, dialect)  # type: ignore[arg-type]
    context = SimpleNamespace(context_id="ctx", closed=False, lose=lambda _fault: None)

    for _ in range(64):
        connection.send(context, {"text": "x"})  # type: ignore[arg-type]
    with pytest.raises(asyncio.QueueFull):
        connection.send(context, {"text": "x"})  # type: ignore[arg-type]
    await connection.close()
