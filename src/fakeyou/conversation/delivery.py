import asyncio
from collections.abc import AsyncIterator
from typing import Protocol

from fakeyou.conversation.reply_planner import SpokenChunk
from fakeyou.speech.contract import PreparedSpeech

LOOKAHEAD_DEPTH = 2


class SentenceSink(Protocol):
    async def prepare(self, sentence: str, language: str) -> PreparedSpeech | None: ...

    async def say(self, prepared: PreparedSpeech) -> None: ...


async def _deliver(replies: AsyncIterator[SpokenChunk], sink: SentenceSink) -> None:
    queue: asyncio.Queue[PreparedSpeech | None] = asyncio.Queue(maxsize=LOOKAHEAD_DEPTH + 1)
    slots = asyncio.Semaphore(LOOKAHEAD_DEPTH)
    producer = asyncio.create_task(_produce(replies, sink, queue, slots))
    taken: list[PreparedSpeech] = []
    try:
        while True:
            sentence = await queue.get()
            if sentence is None:
                break
            slots.release()
            taken.append(sentence)
            await sink.say(sentence)
        await producer
    finally:
        await _close_producer(producer)
        for sentence in taken:
            await sentence.aclose()
        await _close_queued(queue)


async def _produce(
    replies: AsyncIterator[SpokenChunk],
    sink: SentenceSink,
    queue: asyncio.Queue[PreparedSpeech | None],
    slots: asyncio.Semaphore,
) -> None:
    held: PreparedSpeech | None = None
    try:
        async for chunk in replies:
            await slots.acquire()
            sentence = await sink.prepare(chunk.text, chunk.language)
            if sentence is None:
                slots.release()
                continue
            held = sentence
            queue.put_nowait(sentence)
            held = None
    finally:
        if held is not None:
            await held.aclose()
        queue.put_nowait(None)


async def _close_producer(producer: asyncio.Task[None]) -> None:
    producer.cancel()
    await asyncio.gather(producer, return_exceptions=True)


async def _close_queued(queue: asyncio.Queue[PreparedSpeech | None]) -> None:
    while not queue.empty():
        sentence = queue.get_nowait()
        if sentence is not None:
            await sentence.aclose()
