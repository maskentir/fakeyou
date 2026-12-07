import ipaddress
from dataclasses import dataclass

from fakeyou.api.auth import Principal
from fakeyou.catalog.errors import ErrorCode, FakeYouError

_WINDOW_SECONDS = 60.0
IPV6 = 6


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


_TRACKED_ADDRESSES = 10_000


def _address_key(address: str) -> str:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    if parsed.version == IPV6:
        return str(ipaddress.ip_network(f"{parsed}/64", strict=False))
    return str(parsed)


class FailedSignIns:
    def __init__(self, limit_per_minute: int) -> None:
        self._limit = limit_per_minute
        self._windows: dict[str, _Window] = {}

    def record(self, address: str, *, at: float) -> None:
        key = _address_key(address)
        window = self._windows.get(key)
        if window is None or at - window.start >= _WINDOW_SECONDS:
            if len(self._windows) >= _TRACKED_ADDRESSES:
                self._windows = {
                    tracked: kept
                    for tracked, kept in self._windows.items()
                    if at - kept.start < _WINDOW_SECONDS
                }
            self._windows[key] = _Window(start=at, count=1)
            return
        window.count += 1
        if window.count > self._limit:
            raise FakeYouError(ErrorCode.API_RATE_LIMITED)

    @property
    def tracked_addresses(self) -> int:
        return len(self._windows)
