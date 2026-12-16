"""Deterministic text transforms applied to every transcript.

Runs before the optional LLM pass and always completes in well under a millisecond. Order
matters: aliases are applied before filler stripping so a glossary term containing a filler
word cannot be damaged, and the RTL mark is added last so nothing later re-inspects the
first character.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .glossary import Glossary
from ..config import InjectConfig, PostConfig
from ..util import logging as log
from ..util.text import apply_rtl_mark, collapse_whitespace, hebrew_ratio

_log = log.get("post")


@dataclass
class PipelineResult:
    text: str
    alias_replacements: int = 0
    fillers_removed: int = 0
    spaces_restored: int = 0


# Insert a missing space after sentence-ending punctuation. Deliberately narrow: it only
# fires when a lowercase or Hebrew letter is followed by punctuation and then a capital or
# Hebrew letter. That catches "works.But" while leaving "marbel.example" (lowercase after),
# "3.14" (digits), "test.py" (lowercase) and "U.S.A" (uppercase before) untouched.
_MISSING_SPACE = re.compile("(?<=[a-zא-ת])([.!?])(?=[A-Zא-ת])")

# Restore capitalisation at the start of a sentence. Needed because removing a filler like
# "Um," from "I think so. Um, do you agree?" leaves the next word lowercased.
_SENTENCE_START = re.compile(r"([.!?]\s+)([a-z])")


def _fix_sentence_spacing(text: str) -> tuple[str, int]:
    return _MISSING_SPACE.subn(r"\1 ", text)


def _recapitalize(text: str) -> str:
    return _SENTENCE_START.sub(lambda m: m.group(1) + m.group(2).upper(), text)


def _strip_fillers(text: str, fillers: list[str]) -> tuple[str, int]:
    if not fillers:
        return text, 0
    removed = 0
    for filler in fillers:
        if not filler.strip():
            continue
        # Only whole words, and only when flanked by whitespace or sentence boundaries.
        pattern = re.compile(rf"(?<!\w){re.escape(filler)}(?!\w)[,]?\s*", re.IGNORECASE)
        text, n = pattern.subn("", text)
        removed += n
    if removed:
        # A filler that stood between a comma and a full stop ("לגבי, אממ. מה") leaves the
        # two punctuation marks side by side; keep only the second.
        text = re.sub(r"\s+([,.;?!])", r"\1", text)
        text = re.sub(r",(?=[,.;?!])", "", text)
    return text, removed


def run(
    text: str,
    glossary: Glossary | None,
    post_cfg: PostConfig,
    inject_cfg: InjectConfig,
) -> PipelineResult:
    if not text:
        return PipelineResult(text="")

    out = collapse_whitespace(text)
    replacements = 0
    fillers = 0

    if glossary is not None and post_cfg.apply_aliases:
        out, replacements = glossary.apply_aliases(out)

    if post_cfg.strip_fillers:
        heb = hebrew_ratio(out)
        wanted = list(post_cfg.fillers_he) if heb >= 0.5 else list(post_cfg.fillers_en)
        out, fillers = _strip_fillers(out, wanted)

    out = collapse_whitespace(out)

    # Speech engines regularly run sentences together ("It works.But then..."), and
    # stripping a filler from the head of a sentence leaves the next word lowercased.
    out, spaces_added = _fix_sentence_spacing(out)
    out = _recapitalize(out)

    # Capitalise a lone leading latin letter; Hebrew has no case so this is a no-op there.
    if out and out[0].isascii() and out[0].isalpha():
        out = out[0].upper() + out[1:]

    out = apply_rtl_mark(out, inject_cfg.rtl_mark)

    if replacements or fillers or spaces_added:
        _log.debug(
            "pipeline: %d alias replacements, %d fillers removed, %d spaces restored",
            replacements, fillers, spaces_added,
        )
    return PipelineResult(
        text=out,
        alias_replacements=replacements,
        fillers_removed=fillers,
        spaces_restored=spaces_added,
    )
