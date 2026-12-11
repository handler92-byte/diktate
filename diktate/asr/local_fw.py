"""Offline transcription via faster-whisper (CTranslate2).

Selectable from the tray for sensitive dictation or when there is no network. Slower than
the cloud path on this hardware - CTranslate2 is CPU-and-CUDA only, so the Arc iGPU sits
idle - but it never sends audio anywhere.

Two settings here are counter-intuitive and deliberate:
* `cpu_threads=4`, not 8. This CPU is 4 P-cores plus 4 low-power E-cores with no
  hyper-threading; letting CTranslate2 spread across all of them measurably hurts.
* `prefix` is never set. faster-whisper silently ignores `hotwords` when `prefix` is not
  None, which would quietly disable glossary biasing.
"""

from __future__ import annotations

import threading
import time

from .base import AsrProvider, AsrRequest, AsrUnavailable, Health, TranscriptResult
from ..audio import capture
from ..config import LocalFwConfig
from ..util import logging as log

_log = log.get("asr.local")

_HOTWORD_LIMIT = 40


class FasterWhisperProvider(AsrProvider):
    name = "local_fw"
    supports_streaming = False
    requires_network = False

    def __init__(self, cfg: LocalFwConfig, language_hints: tuple[str, ...] = ("en", "he")):
        self.cfg = cfg
        self.language_hints = language_hints
        self._model = None
        self._lock = threading.Lock()
        self._load_error: str | None = None

    def available(self) -> tuple[bool, str]:
        try:
            import faster_whisper  # noqa: F401
        except ImportError:
            return False, "faster-whisper is not installed (pip install faster-whisper)"
        if self._load_error:
            return False, self._load_error
        return True, ""

    def health(self) -> Health:
        return Health.DOWN if self._load_error else Health.OK

    def warmup(self) -> None:
        with self._lock:
            if self._model is not None:
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                self._load_error = "faster-whisper is not installed"
                raise AsrUnavailable(self._load_error) from exc

            started = time.perf_counter()
            _log.info("loading %s (%s, %s)", self.cfg.model, self.cfg.device, self.cfg.compute_type)
            try:
                self._model = WhisperModel(
                    self.cfg.model,
                    device=self.cfg.device,
                    compute_type=self.cfg.compute_type,
                    cpu_threads=self.cfg.cpu_threads,
                )
            except Exception as exc:
                self._load_error = f"could not load model: {exc}"
                raise AsrUnavailable(self._load_error) from exc
            _log.info("model loaded in %.1fs", time.perf_counter() - started)

        # One silent buffer forces lazy kernel initialisation so the first real
        # utterance is not several hundred ms slower than the rest.
        try:
            silence = capture.pcm_to_float(b"\x00\x00" * 16000)
            segs, _ = self._model.transcribe(silence, beam_size=1, language="en")
            list(segs)
        except Exception:
            pass

    def transcribe(self, pcm: bytes, req: AsrRequest) -> TranscriptResult:
        if self._model is None:
            self.warmup()
        assert self._model is not None

        audio = capture.pcm_to_float(pcm)
        hotwords = " ".join(list(req.glossary_terms)[:_HOTWORD_LIMIT]) or None
        language = self.language_hints[0] if len(self.language_hints) == 1 else None

        started = time.perf_counter()
        segments, info = self._model.transcribe(
            audio,
            language=language,
            beam_size=self.cfg.beam_size,
            hotwords=hotwords,
            condition_on_previous_text=False,
            # We already trimmed with our own VAD; running it twice clips the first phoneme.
            vad_filter=False,
        )
        text = "".join(seg.text for seg in segments).strip()
        elapsed = int((time.perf_counter() - started) * 1000)

        _log.info(
            "local %s -> %d chars in %d ms (lang=%s p=%.2f)",
            self.cfg.model, len(text), elapsed,
            getattr(info, "language", "?"), getattr(info, "language_probability", 0.0),
        )
        return TranscriptResult(
            text=text,
            provider=self.name,
            model=self.cfg.model,
            detected_language=getattr(info, "language", None),
            confidence=getattr(info, "language_probability", None),
            latency_ms=elapsed,
        )

    def close(self) -> None:
        with self._lock:
            self._model = None
