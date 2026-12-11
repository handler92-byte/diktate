"""Soniox realtime streaming transcription.

This is the primary engine because it is the only option that does both things this app
needs: it streams *during* the key hold (so transcription is nearly finished by the time
the user lets go), and it handles mid-sentence Hebrew/English switching with one
multilingual model and no forced language token.

Protocol, in order:
  1. connect, send a JSON config frame
  2. send raw PCM as binary frames while the user speaks
  3. on release, keep streaming ~200 ms of trailing audio, then send {"type":"finalize"}
  4. read tokens until the "<fin>" sentinel arrives
  5. send an empty frame to close gracefully, read {"finished": true}

Written against `websockets` directly rather than the SDK: the wire protocol is small and
stable, whereas the SDK was recently rewritten and would sit on the latency-critical path.
"""

from __future__ import annotations

import json
import queue
import threading
import time

from websockets.exceptions import ConnectionClosedOK
from websockets.sync.client import connect

from .base import (
    AsrProvider,
    HealthFlag,
    AsrRequest,
    AsrSession,
    AsrUnavailable,
    Health,
    TranscriptResult,
)
from ..config import SonioxConfig, api_key
from ..util import logging as log

_log = log.get("asr.soniox")

FIN_SENTINEL = "<fin>"

# The server sends a message at least every ~1.1 s for as long as audio is arriving,
# through silence too (measured). Four seconds without one is not a pause, it is a dead
# connection - and a dead connection looks exactly like a live one from the sending
# side, which is how a whole dictation was once streamed into nothing and only found
# out at the end.
STALL_S = 4.0
MAX_RECONNECTS = 2


class SonioxSession(AsrSession):
    """One dictation's stream, which survives the connection underneath it dying.

    Everything fed is kept, along with where each finalised token starts in it. When
    the connection drops or goes silent, a new one is opened and the audio is replayed
    into it from the start of the last finalised *word*; the text before that word
    stays, and the new connection's tokens continue from there. Falling back to the
    offline engine is far worse than this - much slower, no live text, and effectively
    no Hebrew - so that is kept for when reconnecting itself fails.

    The word boundary matters. Tokens are sub-word pieces, so the finalised text can
    end mid-word; resuming exactly there hands the new connection half a word with no
    context, and it invents something for it (measured: a Hebrew word came back with
    "She" spliced into it).
    """

    def __init__(self, ws, cfg: SonioxConfig, req: AsrRequest, reconnect=None):
        self._ws = ws
        self._cfg = cfg
        self._req = req
        self._reconnect = reconnect     # () -> a new configured websocket, or raises
        self._reconnects = 0
        self._gen = 0                   # bumped per connection; stale readers stand down
        self._audio = bytearray()       # all audio fed, so a lost stretch can be replayed
        self._base_ms = 0               # where this connection starts within that audio
        self._conn_tokens: list[tuple[str, int | None]] = []   # its final tokens: text, start_ms
        self._replayed_s = 0.0          # backlog handed to the newest connection
        self._fatal = False             # the server refused us; reconnecting cannot help
        self._dead = False              # recovery was tried and failed
        self._server_done = False       # the server closed cleanly before we finished
        self._final: list[str] = []
        self._partial: list[str] = []
        self._languages: set[str] = set()
        self._confidences: list[float] = []
        self._done = threading.Event()
        self._fin_seen = threading.Event()
        self._error: Exception | None = None
        self._lock = threading.Lock()
        self._closed = False
        self._started = time.perf_counter()
        self._last_rx = time.monotonic()
        self._start_reader()

    # -- reader thread ------------------------------------------------------

    def _start_reader(self) -> None:
        threading.Thread(
            target=self._read_loop, args=(self._ws, self._gen), name="soniox-read", daemon=True
        ).start()

    def _read_loop(self, ws, gen: int) -> None:
        error: Exception | None = None
        try:
            for message in ws:
                if gen != self._gen:
                    return              # superseded by a reconnect
                self._last_rx = time.monotonic()
                if isinstance(message, bytes):
                    continue
                payload = json.loads(message)

                if payload.get("error_code") or payload.get("error_message"):
                    self._fatal = True
                    raise AsrUnavailable(
                        f"soniox error {payload.get('error_code')}: "
                        f"{payload.get('error_message')}"
                    )

                partial: list[str] = []
                for tok in payload.get("tokens", []):
                    text = tok.get("text", "")
                    if text == FIN_SENTINEL:
                        self._fin_seen.set()
                        continue
                    if tok.get("language"):
                        self._languages.add(tok["language"])
                    if tok.get("is_final"):
                        start = tok.get("start_ms")
                        with self._lock:
                            if self._seam_needs_space(text):
                                text = " " + text
                            self._final.append(text)
                            self._conn_tokens.append(
                                (text, int(start) if start is not None else None)
                            )
                        if tok.get("confidence") is not None:
                            self._confidences.append(float(tok["confidence"]))
                    else:
                        partial.append(text)

                with self._lock:
                    self._partial = partial

                if payload.get("finished"):
                    break
        except ConnectionClosedOK:
            # A clean server-side close is how a completed stream normally ends. Only
            # treat it as a failure if it arrived before we had any transcript, which
            # would mean the stream was cut short.
            if not self._final:
                error = AsrUnavailable("soniox closed the stream before transcribing")
        except Exception as exc:  # noqa: BLE001 - surfaced to finalize()
            error = exc
        finally:
            if gen == self._gen:
                if error is not None:
                    self._error = error
                self._done.set()
                self._fin_seen.set()

    # -- recovery -----------------------------------------------------------

    def _stalled(self) -> bool:
        return not self._done.is_set() and time.monotonic() - self._last_rx > STALL_S

    def _recover(self, why: str) -> bool:
        """Swap in a fresh connection and replay what the old one never finalised."""
        if self._dead:
            return False
        if self._reconnect is None or self._fatal or self._reconnects >= MAX_RECONNECTS:
            self._dead = True
            if self._error is None:
                self._error = AsrUnavailable(f"soniox stream {why}")
            return False
        self._reconnects += 1
        self._gen += 1                  # orphan the old reader before touching state
        old = self._ws
        # In the background: closing a dead connection waits out its close timeout.
        threading.Thread(target=self._close_quietly, args=(old,), daemon=True).start()

        # Keep this connection's text up to its last word start and replay from there.
        # A token that opens a word carries the leading space. With no such token (or
        # no timings), nothing of this connection's is safe to keep: replay all of it.
        with self._lock:
            tokens, self._conn_tokens = self._conn_tokens, []
            keep = 0
            resume_ms = self._base_ms
            for i in range(len(tokens) - 1, 0, -1):
                text, start = tokens[i]
                if text[:1].isspace() and start is not None:
                    keep = i
                    # A little lead-in, so the word's first consonant is not clipped.
                    resume_ms = self._base_ms + max(0, start - 60)
                    break
            dropped = len(tokens) - keep
            if dropped:
                del self._final[len(self._final) - dropped :]
            self._partial = []

        bytes_per_ms = self._req.sample_rate * 2 // 1000
        offset = min(len(self._audio), resume_ms * bytes_per_ms)
        offset -= offset % 2
        backlog = bytes(self._audio[offset:])
        seconds = len(backlog) / (bytes_per_ms * 1000)
        try:
            ws = self._reconnect()
            self._ws = ws
            self._base_ms = offset // bytes_per_ms
            self._replayed_s = seconds
            self._error = None
            self._closed = False
            self._done.clear()
            self._fin_seen.clear()
            self._last_rx = time.monotonic()
            self._start_reader()
            for i in range(0, len(backlog), 32_000):
                ws.send(backlog[i : i + 32_000])
        except Exception as exc:
            _log.warning("soniox stream %s and could not be re-established: %s", why, exc)
            self._error = exc
            self._dead = True
            return False
        _log.warning(
            "soniox stream %s - reconnected and replayed %.1fs of audio", why, seconds
        )
        return True

    @staticmethod
    def _close_quietly(ws) -> None:
        try:
            ws.close()
        except Exception:
            pass

    # -- AsrSession ---------------------------------------------------------

    def feed(self, pcm: bytes) -> None:
        if not pcm:
            return
        self._audio.extend(pcm)
        if self._dead or self._server_done or self._closed:
            return
        if self._error is not None:
            self._recover("dropped")    # the replay carries this chunk too
            return
        if self._stalled():
            self._recover("went silent")
            return
        try:
            self._ws.send(pcm)
        except ConnectionClosedOK:
            # Server finished with us early; keep whatever it already transcribed.
            self._server_done = True
        except Exception as exc:
            self._error = exc           # the next feed, or finalize, tries to recover

    def _seam_needs_space(self, text: str) -> bool:
        """Whether `text` is a replacement connection's first word, joining kept text.

        A stream's very first token carries no leading space - correct at the start of
        a dictation, but after a reconnect that token continues a sentence. Caller
        holds the lock.
        """
        return bool(
            self._final
            and not self._conn_tokens
            and text
            and not text[:1].isspace()
            and not self._final[-1][-1:].isspace()
        )

    def partial(self) -> str:
        with self._lock:
            tail = "".join(self._partial)
            if self._seam_needs_space(tail):
                tail = " " + tail
            return ("".join(self._final) + tail).strip()

    def _await_fin(self, timeout_s: float) -> bool:
        """Wait for the <fin> marker. False on timeout, error, or a silent connection."""
        # A connection that has just been handed a backlog needs time to work through
        # it, and keeps talking while it does.
        deadline = time.monotonic() + timeout_s + self._replayed_s
        while not self._fin_seen.wait(0.05):
            if time.monotonic() > deadline or self._stalled():
                return False
        return self._error is None

    def finalize(self, timeout_s: float = 8.0) -> TranscriptResult:
        while not self._server_done:
            if self._error is None and not self._stalled():
                try:
                    self._ws.send(json.dumps({"type": "finalize"}))
                    if self._await_fin(timeout_s):
                        break
                except Exception as exc:
                    self._error = exc
            if self._error is None and not self._stalled():
                break                   # alive but slow: keep what has been finalised
            if not self._recover("dropped during finalisation"):
                break

        if self._error:
            self._safe_close()
            raise AsrUnavailable(f"soniox stream failed: {self._error}") from self._error

        # Tear the socket down in the background. The closing handshake - empty frame,
        # server's {"finished": true}, TCP close - costs a few hundred ms and tells us
        # nothing we do not already know, so blocking on it would add that straight to
        # the delay the user feels between releasing the key and seeing text.
        threading.Thread(target=self._graceful_close, name="soniox-close", daemon=True).start()

        with self._lock:
            # Tokens carry their own leading whitespace; joining with spaces would
            # double them up.
            text = "".join(self._final).strip()

        lang = None
        if self._languages:
            lang = sorted(self._languages)[0] if len(self._languages) == 1 else "mixed"
        conf = sum(self._confidences) / len(self._confidences) if self._confidences else None

        return TranscriptResult(
            text=text,
            provider="soniox",
            model=self._cfg.model,
            detected_language=lang,
            confidence=conf,
            latency_ms=int((time.perf_counter() - self._started) * 1000),
        )

    def abort(self) -> None:
        self._safe_close()

    def _graceful_close(self) -> None:
        try:
            self._ws.send("")          # empty frame = end of stream
        except Exception:
            pass
        self._done.wait(timeout=2.0)
        self._safe_close()

    def _safe_close(self) -> None:
        self._dead = True               # nothing after this may reopen the stream
        if self._closed:
            return
        self._closed = True
        try:
            self._ws.close()
        except Exception:
            pass


class SonioxProvider(AsrProvider):
    name = "soniox"
    supports_streaming = True
    requires_network = True

    def __init__(self, cfg: SonioxConfig, language_hints: tuple[str, ...] = ("en", "he")):
        self.cfg = cfg
        self.language_hints = language_hints
        self._health = HealthFlag()
        self._probe: threading.Thread | None = None

    def available(self) -> tuple[bool, str]:
        if not api_key(self.cfg.api_key_env):
            return False, f"{self.cfg.api_key_env} is not set"
        return True, ""

    def health(self) -> Health:
        return self._health.value

    def verify_key(self) -> tuple[bool, str]:
        """Open a stream and immediately close it, to prove the key is accepted.

        Worth doing explicitly: a wrong key looks completely fine until the first
        dictation, which then silently falls back to a far slower engine.
        """
        key = api_key(self.cfg.api_key_env)
        if not key:
            return False, f"{self.cfg.api_key_env} is not set"
        try:
            ws = connect(self.cfg.url, open_timeout=self.cfg.connect_timeout_s, close_timeout=2.0)
        except Exception as exc:
            return False, f"cannot reach Soniox: {exc}"
        try:
            ws.send(json.dumps(self._config_frame(key, AsrRequest())))
            # A bad key is reported as an error frame rather than a refused connection.
            ws.send(b"\x00\x00" * 160)
            try:
                message = ws.recv(timeout=4.0)
                payload = json.loads(message) if isinstance(message, str) else {}
                if payload.get("error_code"):
                    return False, f"{payload.get('error_code')}: {payload.get('error_message')}"
            except TimeoutError:
                pass          # silence produced no tokens, which means the key was accepted
            return True, ""
        except Exception as exc:
            text = str(exc)
            if "401" in text or "Incorrect API key" in text:
                return False, "key rejected (401 Incorrect API key)"
            return False, text
        finally:
            try:
                ws.close()
            except Exception:
                pass

    def _config_frame(self, key: str, req: AsrRequest) -> dict:
        frame: dict = {
            "api_key": key,
            "model": self.cfg.model,
            "audio_format": "pcm_s16le",
            "sample_rate": req.sample_rate,
            "num_channels": 1,
            "language_hints": list(self.language_hints),
            "enable_language_identification": True,
            # Push-to-talk means we own the endpoint; never let the server guess.
            "enable_endpoint_detection": False,
        }
        terms = list(req.glossary_terms)[: self.cfg.max_context_terms]
        context: dict = {}
        general = [
            {"key": str(k), "value": str(v)} for k, v in (self.cfg.context or {}).items() if v
        ]
        if general:
            context["general"] = general
        if terms:
            context["terms"] = terms
        if req.context_text:
            context["text"] = req.context_text
        if context:
            frame["context"] = context
        return frame

    def _start_recovery_probe(self) -> None:
        """Watch for the network coming back after a failed connect.

        The DOWN verdict lapses on its own, but the blip that earns it - waking from
        standby, mostly - usually heals within seconds, not 45. While the verdict
        stands every dictation runs on the batch fallback: no live words on screen,
        slower, no cleanup pass. Probing ends that window the moment it can.
        """
        if self._probe is not None and self._probe.is_alive():
            return
        self._probe = threading.Thread(
            target=self._probe_recovery, name="soniox-probe", daemon=True
        )
        self._probe.start()

    def _probe_recovery(self) -> None:
        import socket
        from urllib.parse import urlparse

        host = urlparse(self.cfg.url).hostname or "stt-rt.soniox.com"
        deadline = time.monotonic() + self._health.ttl_s
        while time.monotonic() < deadline:
            if self._health.value is not Health.DOWN:
                return                      # already recovered through other means
            try:
                with socket.create_connection((host, 443), timeout=2.0):
                    self._health.ok()
                    _log.info("soniox reachable again - resuming streaming")
                    return
            except OSError:
                time.sleep(3.0)

    def open(self, req: AsrRequest) -> SonioxSession:
        key = api_key(self.cfg.api_key_env)
        if not key:
            raise AsrUnavailable(f"{self.cfg.api_key_env} is not set")
        # One retry on failure. The common failure is the first dictation after waking
        # from standby, sent while Wi-Fi is still reassociating - by the time the first
        # attempt has timed out, the network is often simply back.
        last_exc: Exception | None = None
        ws = None
        for attempt_timeout in (self.cfg.connect_timeout_s, 4.0):
            try:
                ws = self._connect(key, req, attempt_timeout)
                break
            except Exception as exc:
                last_exc = exc
        if ws is None:
            self._health.down()
            self._start_recovery_probe()
            raise AsrUnavailable(f"soniox connect failed: {last_exc}") from last_exc

        self._health.ok()
        _log.debug("soniox stream opened (%d glossary terms)", len(req.glossary_terms))
        # Mid-dictation reconnects get one 4 s attempt each: long enough for a TLS
        # handshake through the content filter, short enough that the audio queueing up
        # behind it stays small.
        return SonioxSession(
            ws, self.cfg, req, reconnect=lambda: self._connect(key, req, 4.0)
        )

    def _connect(self, key: str, req: AsrRequest, timeout_s: float):
        """A websocket with the config frame already sent, or an exception."""
        ws = connect(
            self.cfg.url,
            open_timeout=timeout_s,
            close_timeout=2.0,
            max_size=None,
        )
        try:
            ws.send(json.dumps(self._config_frame(key, req)))
        except Exception:
            try:
                ws.close()
            except Exception:
                pass
            raise
        return ws
