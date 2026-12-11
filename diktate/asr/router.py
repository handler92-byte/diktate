"""Provider selection, health tracking and failover.

Exposes a single `run()` that hides the streaming/batch distinction, so the state machine
never branches on provider type.

The failover detail that matters: every frame handed to a streaming provider is also kept
in a local buffer. If the stream dies mid-utterance we still have the audio and can hand it
to the next provider as a batch job, so the user gets a slower result rather than a lost
dictation. That buffer is needed for history and the eval corpus anyway.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Iterator

from .base import AsrError, AsrProvider, AsrRequest, AsrUnavailable, Health, TranscriptResult
from ..util import logging as log

_log = log.get("asr.router")

_NETWORK_PROBE = ("stt-rt.soniox.com", 443)
_NETWORK_TTL_S = 15.0


class NetworkMonitor:
    """Cached liveness flag. Never probed synchronously on the hotkey path."""

    def __init__(self, host_port: tuple[str, int] = _NETWORK_PROBE):
        self._host, self._port = host_port
        self._online = True
        self._checked = 0.0
        self._lock = threading.Lock()

    def mark_down(self) -> None:
        with self._lock:
            self._online = False
            self._checked = time.monotonic()

    @property
    def online(self) -> bool:
        with self._lock:
            fresh = (time.monotonic() - self._checked) < _NETWORK_TTL_S
            if fresh:
                return self._online
        state = self._probe()
        with self._lock:
            self._online = state
            self._checked = time.monotonic()
        return state

    def _probe(self) -> bool:
        try:
            with socket.create_connection((self._host, self._port), timeout=2.0):
                return True
        except OSError:
            return False

    def refresh_async(self) -> None:
        threading.Thread(target=lambda: self.online, daemon=True).start()


class ProviderRouter:
    def __init__(
        self,
        providers: dict[str, AsrProvider],
        chain: list[str],
        cooldown_s: int = 120,
        network: NetworkMonitor | None = None,
    ):
        self.providers = providers
        self.chain = [n for n in chain if n in providers]
        self.cooldown_s = cooldown_s
        self.network = network or NetworkMonitor()
        self._cooldowns: dict[str, float] = {}
        self._strikes: dict[str, int] = {}
        self._pin: str | None = None

    # -- selection ----------------------------------------------------------

    def pin(self, name: str | None) -> None:
        """Force a provider from the tray menu. None restores automatic selection."""
        if name is not None and name not in self.providers:
            raise KeyError(name)
        self._pin = name
        _log.info("engine pinned to %s", name or "auto")

    @property
    def pinned(self) -> str | None:
        return self._pin

    def _usable(self, name: str) -> tuple[bool, str]:
        provider = self.providers[name]
        until = self._cooldowns.get(name, 0.0)
        if time.monotonic() < until:
            return False, f"cooling down for {int(until - time.monotonic())}s"
        ok, reason = provider.available()
        if not ok:
            return False, reason
        # No separate "are we online?" gate here. It used to probe with a blocking TCP
        # connect on the hotkey path, and a single failed probe - a Wi-Fi blip, or the
        # moments after waking from standby - skipped the cloud engine outright and sent
        # the dictation to the local model, which costs ~36 s just to load. Connecting to
        # the provider *is* the probe: if it genuinely fails, the router falls back.
        # A DOWN verdict is a hint with an expiry date, not a tombstone - see
        # HealthFlag. Benching a provider for real is the router's job (`penalise`), and
        # that has a cooldown the user can wait out.
        if provider.health() is Health.DOWN:
            return False, "unhealthy, will retry shortly"
        return True, ""

    def order(self) -> list[str]:
        if self._pin:
            return [self._pin]
        return list(self.chain)

    def select(self) -> tuple[AsrProvider | None, list[str]]:
        notes = []
        for name in self.order():
            ok, reason = self._usable(name)
            if ok:
                return self.providers[name], notes
            notes.append(f"{name}: {reason}")
        return None, notes

    def penalise(self, name: str) -> None:
        """Bench a provider, but only after it fails twice in a row.

        A single transient failure on the primary engine should not exile it for minutes
        and drop every following dictation onto a much slower fallback. The strike is
        cleared by the next success.
        """
        strikes = self._strikes.get(name, 0) + 1
        self._strikes[name] = strikes
        if strikes < 2:
            _log.info("provider %s failed once; will retry next time", name)
            return
        self._cooldowns[name] = time.monotonic() + self.cooldown_s
        _log.warning("provider %s failed %d times, benched for %ds", name, strikes, self.cooldown_s)

    def clear_strikes(self, name: str) -> None:
        if self._strikes.pop(name, None):
            _log.debug("provider %s recovered", name)

    def status(self) -> list[tuple[str, bool, str]]:
        return [(n, *self._usable(n)) for n in self.chain]

    # -- execution ----------------------------------------------------------

    def run(
        self,
        frames: Iterator[bytes],
        req: AsrRequest,
        on_partial: Callable[[str], None] | None = None,
        tail_wait: Callable[[], None] | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> TranscriptResult:
        """Consume `frames` and return a transcript.

        `frames` yields PCM chunks and stops when the user releases the hotkey.
        `tail_wait` is called after the frames run out, letting the caller stream a short
        trailing silence before finalisation (Soniox wants ~200 ms).
        """
        provider, notes = self.select()
        if provider is None:
            raise AsrUnavailable("no usable speech provider - " + "; ".join(notes) or "none configured")
        if notes:
            _log.info("skipped providers: %s", "; ".join(notes))

        buffered = bytearray()
        try:
            if provider.supports_streaming:
                result = self._run_streaming(
                    provider, frames, req, buffered, on_partial, tail_wait
                )
            else:
                for chunk in frames:
                    buffered.extend(chunk)
                result = self._run_batch(provider, bytes(buffered), req)
            self.clear_strikes(provider.name)
            return result
        except AsrUnavailable as exc:
            _log.warning("%s failed (%s); attempting fallback", provider.name, exc)
            self.penalise(provider.name)
            if provider.requires_network and "connect" in str(exc).lower():
                self.network.mark_down()
            if on_status:
                # Without this the overlay sits on a generic caption for the whole
                # detour and the tool looks frozen rather than degraded.
                try:
                    on_status("No connection - transcribing offline, slower")
                except Exception:
                    pass
            # A streaming provider that fails inside open() has not pulled a single frame,
            # so the buffer is empty and the fallback would faithfully transcribe silence.
            # That is how one dictation came back as "nothing transcribed (0 ms audio)"
            # and was simply lost. The generator is still live and the mic is still
            # filling it, so collect the rest of the utterance before handing it over.
            for chunk in frames:
                buffered.extend(chunk)
            return self._fallback(provider.name, bytes(buffered), req)

    def _run_streaming(
        self,
        provider: AsrProvider,
        frames: Iterator[bytes],
        req: AsrRequest,
        buffered: bytearray,
        on_partial: Callable[[str], None] | None,
        tail_wait: Callable[[], None] | None,
    ) -> TranscriptResult:
        session = provider.open(req)
        try:
            last_partial = ""
            for chunk in frames:
                if req.cancel.is_set():
                    session.abort()
                    raise AsrError("cancelled")
                buffered.extend(chunk)
                session.feed(chunk)
                if on_partial:
                    text = session.partial()
                    if text and text != last_partial:
                        last_partial = text
                        on_partial(text)
            if tail_wait:
                tail_wait()
            return session.finalize()
        except AsrError:
            session.abort()
            raise
        except Exception as exc:
            session.abort()
            raise AsrUnavailable(str(exc)) from exc

    def _run_batch(self, provider: AsrProvider, pcm: bytes, req: AsrRequest) -> TranscriptResult:
        if not pcm:
            return TranscriptResult(text="", provider=provider.name)
        return provider.transcribe(pcm, req)

    def _fallback(self, failed: str, pcm: bytes, req: AsrRequest) -> TranscriptResult:
        """Re-run the buffered audio through the next usable provider."""
        for name in self.order():
            if name == failed:
                continue
            ok, reason = self._usable(name)
            if not ok:
                _log.debug("fallback skip %s: %s", name, reason)
                continue
            provider = self.providers[name]
            try:
                _log.info("falling back to %s", name)
                return self._run_batch(provider, pcm, req)
            except AsrUnavailable as exc:
                _log.warning("fallback %s also failed: %s", name, exc)
                self.penalise(name)
        raise AsrUnavailable("all providers failed")
