"""Script detection and bidirectional-text helpers."""

from __future__ import annotations

import re
import unicodedata

RLM = "‏"  # RIGHT-TO-LEFT MARK

_HEBREW = re.compile(r"[֐-׿יִ-ﭏ]")
_LATIN = re.compile(r"[A-Za-z]")
_NIQQUD = re.compile(r"[֑-ׇ]")
_BIDI_MARKS = re.compile(r"[‎‏‪-‮⁦-⁩]")
_WORD = re.compile(r"\w+", re.UNICODE)


def hebrew_ratio(text: str) -> float:
    """Fraction of *words* that are Hebrew.

    Counted per word rather than per character on purpose. English words are far longer
    than Hebrew ones, so "Kubernetes לא עובד" is 37% Hebrew by character but 67% by word,
    and the word figure is the one that matches how a reader perceives the line.
    """
    heb = lat = 0
    for tok in _WORD.findall(text):
        if _HEBREW.search(tok):
            heb += 1
        elif _LATIN.search(tok):
            lat += 1
    total = heb + lat
    return heb / total if total else 0.0


def dominant_script(text: str) -> str:
    r = hebrew_ratio(text)
    if r >= 0.7:
        return "he"
    if r <= 0.3:
        return "en"
    return "mixed"


def starts_with_latin(text: str) -> bool:
    for ch in text:
        if _HEBREW.match(ch):
            return False
        if _LATIN.match(ch):
            return True
    return False


def apply_rtl_mark(text: str, mode: str = "auto") -> str:
    """Prefix RLM so a Hebrew paragraph opening with a Latin word still lays out RTL.

    Gmail and WhatsApp Web derive paragraph direction from the first strong character,
    so "Kubernetes לא עובד" renders LTR without this.
    """
    if not text or mode == "never":
        return text
    if mode == "always":
        return RLM + text if not text.startswith(RLM) else text
    if hebrew_ratio(text) >= 0.6 and starts_with_latin(text):
        return RLM + text
    return text


def normalize_for_compare(text: str) -> str:
    """Aggressive normalization used by the eval harness and the correction miner."""
    text = unicodedata.normalize("NFC", text)
    text = _NIQQUD.sub("", text)
    text = _BIDI_MARKS.sub("", text)
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    text = text.replace("–", "-").replace("—", "-")
    text = re.sub(r"\s+", " ", text).strip()
    return "".join(c.lower() if c.isascii() else c for c in text)


def tokenize(text: str) -> list[str]:
    return _WORD.findall(text)


def scripts_differ(a: str, b: str) -> bool:
    return dominant_script(a) != dominant_script(b)


def collapse_whitespace(text: str) -> str:
    return re.sub(r"[ \t]+", " ", text).strip()
