from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from fakeyou.foundation.transcript import TranscriptUpdate
from fakeyou.observability.provider_faults import FaultEvidence, ProviderFault


class TranscriptionError(RuntimeError):
    pass


class SttConnectionLost(TranscriptionError):
    pass


class SttProviderRejected(TranscriptionError):
    def __init__(self, fault: ProviderFault) -> None:
        super().__init__(f"STT provider rejected the session ({fault.kind})")
        self.fault = fault


def rejection_fault(error_type: str, error_code: str) -> ProviderFault:
    evidence = FaultEvidence(detail=error_code or error_type or None)
    if "quota" in error_code:
        return ProviderFault("stt", "payment_required", evidence=evidence)
    if error_type == "rate_limit_error":
        return ProviderFault("stt", "rate_limited", evidence=evidence, retryable=True)
    if error_type in ("authentication_error", "permission_error"):
        return ProviderFault("stt", "unauthorized", evidence=evidence)
    return ProviderFault("stt", "bad_request", evidence=evidence)


class KeywordSource:
    def __init__(self, terms: Sequence[str] = ()) -> None:
        self._base = tuple(dict.fromkeys(term for term in terms if term))
        self._context: tuple[str, ...] = ()

    @property
    def terms(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys((*self._base, *self._context)))

    def update(self, terms: Sequence[str]) -> bool:
        merged = tuple(dict.fromkeys(term for term in terms if term))
        if merged == self._context:
            return False
        self._context = merged
        return True


TranscriptSink = Callable[[TranscriptUpdate], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class SpeechSinks:
    on_update: TranscriptSink
    on_interim: TranscriptSink
    on_lost: Callable[[TranscriptionError], None]
