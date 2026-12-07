from dataclasses import dataclass

from fakeyou.api.auth import Principal
from fakeyou.catalog.errors import ErrorCode, FakeYouError

_WINDOW_SECONDS = 60.0


@dataclass(slots=True)
class _Window:
    start: float
    count: int


class RateLimiter:
    def __init__(self, limit_per_minute: int) -> None:
        self._limit = limit_per_minute
        self._windows: dict[str, _Window] = {}

    def check(self, principal: Principal, *, at: float) -> None:
        key = principal.owner_id
        window = self._windows.get(key)
        if window is None or at - window.start >= _WINDOW_SECONDS:
            self._windows[key] = _Window(start=at, count=1)
            return
        window.count += 1
        if window.count > self._limit:
            raise FakeYouError(ErrorCode.API_RATE_LIMITED)


class FailedSignIns:
    def __init__(self, limit_per_minute: int) -> None:
        self._limit = limit_per_minute
        self._windows: dict[str, _Window] = {}

    def _current(self, address: str, at: float) -> _Window | None:
        window = self._windows.get(address)
        if window is None or at - window.start >= _WINDOW_SECONDS:
            self._windows.pop(address, None)
            return None
        return window

    def check(self, address: str, *, at: float) -> None:
        window = self._current(address, at)
        if window is not None and window.count >= self._limit:
            raise FakeYouError(ErrorCode.API_RATE_LIMITED)

    def record(self, address: str, *, at: float) -> None:
        window = self._current(address, at)
        if window is None:
            self._windows[address] = _Window(start=at, count=1)
        else:
            window.count += 1
