"""The provider contract.

Streaming and batch providers look identical to the controller. That is the whole point:
it lets the tray switch between Soniox, Groq and a local model without the state machine
knowing, and it lets the eval harness drive production code instead of a parallel
implementation.
"""

from __future__ import annotations

import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum


class Health(str, Enum):
    OK = "ok"
    DEGRADED = "degraded"
    DOWN = "down"


_DOWN_TTL_S = 45.0


class HealthFlag:
    """A provider's verdict on itself, where a bad verdict expires on its own.

    DOWN and the router's refusal to pick a down provider used to deadlock each other.
    Soniox's only route back to OK runs inside open(), and the router will not call open()
    on a provider that says it is down - so one failed connection exiled the cloud engine
    until the process was restarted. A single blip at 23:37 one evening sent every
    dictation for the rest of the night to the local model: no live partial text, several
    seconds slower, and no cleanup pass. A verdict that can never be revisited is not
    health, it is a tombstone. This one lapses, so the next dictation gets to find out.
    """

    def __init__(self, ttl_s: float = _DOWN_TTL_S):
        self.ttl_s = ttl_s
        self._state = Health.OK
        self._until = 0.0

    def ok(self) -> None:
        self._state = Health.OK
        self._until = 0.0

    def down(self) -> None:
        self._state = Health.DOWN
        self._until = time.monotonic() + self.ttl_s

    def degraded(self) -> None:
        self._state = Health.DEGRADED
        self._until = time.monotonic() + self.ttl_s

    @property
    def value(self) -> Health:
        if self._state is not Health.OK and time.monotonic() >= self._until:
            self.ok()
        return self._state


class AsrError(RuntimeError):
    pass


class AsrUnavailable(AsrError):
    """Provider cannot be used at all (missing key, no network, model absent)."""


@dataclass
class AsrRequest:
    sample_rate: int = 16000
    language_hints: tuple[str, ...] = ("en", "he")
    glossary_terms: tuple[str, ...] = ()
    context_text: str = ""
    cancel: threading.Event = field(default_factory=threading.Event)


@dataclass
class TranscriptResult:
    text: str
    provider: str
    model: str = ""
    detected_language: str | None = None
    confidence: float | None = None
    latency_ms: int = 0
    raw: dict | None = None

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


class AsrSession(ABC):
    """A live streaming session. Audio is fed in while the user holds the hotkey."""

    @abstractmethod
    def feed(self, pcm: bytes) -> None: ...

    @abstractmethod
    def finalize(self, timeout_s: float = 8.0) -> TranscriptResult: ...

    @abstractmethod
    def abort(self) -> None: ...

    def partial(self) -> str:
        """Best-effort interim text for the overlay. Never blocks."""
        return ""


class AsrProvider(ABC):
    name: str = "unnamed"
    supports_streaming: bool = False
    requires_network: bool = True

    def warmup(self) -> None:
        """Idempotent: load the model or establish a pooled connection."""

    def health(self) -> Health:
        return Health.OK

    def available(self) -> tuple[bool, str]:
        """(usable, reason-if-not). Checked before the provider is offered to the router."""
        return True, ""

    def open(self, req: AsrRequest) -> AsrSession:
        raise NotImplementedError(f"{self.name} is not a streaming provider")

    def transcribe(self, pcm: bytes, req: AsrRequest) -> TranscriptResult:
        raise NotImplementedError(f"{self.name} is not a batch provider")

    def close(self) -> None:
        """Release long-lived resources."""
