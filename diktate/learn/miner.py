"""Turn a user's edit into a reusable vocabulary correction.

Wispr Flow gets this signal by scraping the focused textbox with UI Automation after each
paste and diffing it. We get a cleaner version of the same signal from the explicit "fix
that" flow: the user tells us what the text should have been, so the pair is a genuine
correction rather than an inferred one (their approach cannot distinguish "I fixed an ASR
error" from "I changed my mind").

The filters exist because most edits are not vocabulary corrections. The one we most want
to catch is transliteration - "קוברנטיס" -> "Kubernetes" - which is the predicted failure
mode of Hebrew-finetuned Whisper models on English technical terms.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass

from rapidfuzz import fuzz

from ..util import logging as log
from ..util.text import dominant_script, tokenize

_log = log.get("learn.miner")

MIN_LEN = 3
MIN_SIMILARITY = 45.0
CONTEXT_WORDS = 4


@dataclass
class Candidate:
    observed: str
    corrected: str
    context: str = ""
    lang: str = ""
    confidence: float = 1.0


def _is_punctuation_only(a: str, b: str) -> bool:
    strip = str.maketrans("", "", ".,!?;:'\"()-–—")
    return a.translate(strip).lower() == b.translate(strip).lower()


def looks_like_transliteration(a: str, b: str) -> bool:
    """Cross-script pair of similar length - the signature of a transliterated term.

    Scripts differ so orthographic similarity is meaningless; length is the only usable
    signal, and Hebrew drops vowels so the transliteration is typically shorter.
    """
    if not a or not b:
        return False
    ratio = len(a) / len(b) if len(b) else 0
    return 0.4 <= ratio <= 2.5


def mine(asr_text: str, final_text: str) -> list[Candidate]:
    """Extract vocabulary corrections from an ASR output and the user's fixed version."""
    if not asr_text or not final_text or asr_text == final_text:
        return []

    a, b = tokenize(asr_text), tokenize(final_text)
    if not a or not b:
        return []

    out: list[Candidate] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b).get_opcodes():
        if tag != "replace":
            continue
        observed = " ".join(a[i1:i2])
        corrected = " ".join(b[j1:j2])

        if len(corrected) < MIN_LEN or len(observed) < MIN_LEN:
            continue
        if corrected.isnumeric() or observed.isnumeric():
            continue
        if _is_punctuation_only(observed, corrected):
            continue

        cross_script = dominant_script(observed) != dominant_script(corrected)
        if cross_script:
            # A different script means similarity scoring is meaningless, so accept only
            # when the shape suggests transliteration rather than a rewrite.
            if not looks_like_transliteration(observed, corrected):
                continue
            confidence = 1.0
        else:
            similarity = fuzz.ratio(observed.lower(), corrected.lower())
            if similarity < MIN_SIMILARITY:
                continue          # a rewrite, not a misrecognition
            confidence = similarity / 100.0

        start = max(0, j1 - CONTEXT_WORDS)
        context = " ".join(b[start : j2 + CONTEXT_WORDS])
        out.append(
            Candidate(
                observed=observed,
                corrected=corrected,
                context=context,
                lang=dominant_script(corrected),
                confidence=confidence,
            )
        )

    if out:
        _log.info("mined %d correction candidate(s)", len(out))
    return out
