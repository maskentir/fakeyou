from fakeyou.audio.graph import PcmQueue


async def test_pcm_queue_bounds_and_drops_oldest_frames() -> None:
    queue = PcmQueue(maxsize=2)

    queue.put(b"one")
    queue.put(b"two")
    queue.put(b"three")

    assert queue.dropped == 1
    assert await queue.get(0.1) == b"two"
    assert await queue.get(0.1) == b"three"
