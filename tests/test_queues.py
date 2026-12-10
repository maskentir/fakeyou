import asyncio

from fakeyou.foundation.queues import put_drop_oldest


async def test_put_drop_oldest_discards_the_oldest_when_full() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue(maxsize=2)

    assert put_drop_oldest(queue, 1) is False
    assert put_drop_oldest(queue, 2) is False
    assert put_drop_oldest(queue, 3) is True

    assert queue.get_nowait() == 2
    assert queue.get_nowait() == 3


async def test_put_drop_oldest_keeps_join_accounting() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
    put_drop_oldest(queue, 1)
    put_drop_oldest(queue, 2)
    queue.get_nowait()
    queue.task_done()

    await asyncio.wait_for(queue.join(), timeout=0.1)
