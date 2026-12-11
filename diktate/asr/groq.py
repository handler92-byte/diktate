"""Groq batch transcription.

A single stateless multipart POST, which is why this is the first provider built: the whole
capture -> transcribe -> inject loop can be proven before WebSockets enter the picture.

Caveats that shape the config defaults:
* No streaming API, so latency is bounded below by upload + inference after key release.
* 10-second minimum billing, so short dictations all cost the same as a 10s clip. At
  $0.04-0.111/hr that is still fractions of a cent.
* `prompt` is capped at 224 tokens and should be in the same language as the audio.
* Runs stock Whisper, whose Hebrew is materially weaker than the fine-tunes, which is why
  `whisper-large-v3` (not turbo) is the default here.
"""

from __future__ import annotations

import time

import httpx

from .base import (
    AsrProvider,
    AsrRequest,
    AsrUnavailable,
    Health,
    HealthFlag,
    TranscriptResult,
)
from ..audio import capture
from ..config import GroqConfig, api_key
from ..util import logging as log

_log = log.get("asr.groq")

# Rough char budget for the prompt field; Groq counts tokens, we approximate to stay clear
# of the 224-token ceiling rather than have the API silently truncate our glossary.
_PROMPT_CHAR_BUDGET = 600


class GroqProvider(AsrProvider):
    name = "groq"
    supports_streaming = False
    requires_network = True

    def __init__(self, cfg: GroqConfig, language_hints: tuple[str, ...] = ("en", "he")):
        self.cfg = cfg
        self.language_hints = language_hints
        self._client: httpx.Client | None = None
        self._health = HealthFlag()

    def available(self) -> tuple[bool, str]:
        if not api_key(self.cfg.api_key_env):
            return False, f"{self.cfg.api_key_env} is not set"
        return True, ""

    def warmup(self) -> None:
        if self._client is None:
            # Keep the client alive so TLS is already negotiated when the user speaks.
            self._client = httpx.Client(http2=False, timeout=self.cfg.timeout_s)

    def health(self) -> Health:
        return self._health.value

    def close(self) -> None:
        if self._client is not None:
            self._client.close()
            self._client = None

    def _prompt(self, req: AsrRequest) -> str | None:
        if not req.glossary_terms:
            return None
        out, total = [], 0
        for term in req.glossary_terms:
            if total + len(term) + 2 > _PROMPT_CHAR_BUDGET:
                break
            out.append(term)
            total += len(term) + 2
        return ", ".join(out) if out else None

    def transcribe(self, pcm: bytes, req: AsrRequest) -> TranscriptResult:
        key = api_key(self.cfg.api_key_env)
        if not key:
            raise AsrUnavailable(f"{self.cfg.api_key_env} is not set")
        self.warmup()
        assert self._client is not None

        wav = capture.pcm_to_wav(pcm, req.sample_rate)
        data: dict[str, str] = {"model": self.cfg.model, "response_format": "verbose_json"}

        prompt = self._prompt(req)
        if prompt:
            data["prompt"] = prompt
        # Only pin a language when the user has committed to exactly one. With both en and
        # he in play, forcing a token is how you get English transliterated into Hebrew.
        if len(self.language_hints) == 1:
            data["language"] = self.language_hints[0]

        started = time.perf_counter()
        try:
            resp = self._client.post(
                self.cfg.url,
                headers={"Authorization": f"Bearer {key}"},
                data=data,
                files={"file": ("audio.wav", wav, "audio/wav")},
            )
        except httpx.HTTPError as exc:
            self._health.down()
            raise AsrUnavailable(f"groq request failed: {exc}") from exc

        if resp.status_code != 200:
            if resp.status_code < 500:
                self._health.degraded()
            else:
                self._health.down()
            raise AsrUnavailable(f"groq HTTP {resp.status_code}: {resp.text[:200]}")

        self._health.ok()
        payload = resp.json()
        elapsed = int((time.perf_counter() - started) * 1000)
        text = (payload.get("text") or "").strip()

        _log.info(
            "groq %s -> %d chars in %d ms (lang=%s)",
            self.cfg.model, len(text), elapsed, payload.get("language"),
        )
        return TranscriptResult(
            text=text,
            provider=self.name,
            model=self.cfg.model,
            detected_language=payload.get("language"),
            latency_ms=elapsed,
            raw=payload,
        )
