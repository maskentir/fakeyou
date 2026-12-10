import asyncio
from contextlib import suppress


def put_drop_oldest[T](queue: asyncio.Queue[T], item: T) -> bool:
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass
    else:
        return False
    discarded = False
    with suppress(asyncio.QueueEmpty):
        queue.get_nowait()
        queue.task_done()
        discarded = True
    with suppress(asyncio.QueueFull):
        queue.put_nowait(item)
    return discarded
