"""Mine two weeks of Wispr Flow history for corrections and writing style.

The 377 MB of recorded audio is the least useful thing in that database - see the note at
the bottom of this module. The valuable part is the 379 dictations the user edited
afterwards: each is a human-verified statement of what the speech engine should have
produced, which is exactly the signal the correction miner wants.
"""

from __future__ import annotations

import os
import sqlite3
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from . import miner
from ..post.glossary import Glossary, is_safe_alias
from ..util import logging as log

_log = log.get("learn.import")

WISPR_DB = Path(os.environ.get("APPDATA", "")) / "Wispr Flow" / "flow.sqlite"


@dataclass
class ImportReport:
    rows_examined: int = 0
    edited_rows: int = 0
    candidates: int = 0
    promoted: int = 0
    rejected: int = 0
    samples: list[tuple[str, str, int]] = None
    rejected_samples: list[tuple[str, str, str]] = None

    def __post_init__(self):
        if self.samples is None:
            self.samples = []
        if self.rejected_samples is None:
            self.rejected_samples = []


def _edit_pairs(db_path: Path) -> list[tuple[str, str]]:
    """(what the engine produced, what the user changed it to)."""
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        rows = conn.execute(
            "SELECT COALESCE(asrText, ''), COALESCE(editedText, '') FROM History "
            "WHERE editedText IS NOT NULL AND TRIM(editedText) <> '' "
            "AND editedText <> asrText"
        ).fetchall()
    except sqlite3.Error as exc:
        _log.warning("could not read Wispr History: %s", exc)
        return []
    finally:
        conn.close()
    return [(a, b) for a, b in rows if a and b]


def run(glossary: Glossary, db_path: Path | None = None, min_count: int = 2) -> ImportReport:
    """Mine correction pairs and promote the ones that recur.

    `min_count` is why this is trustworthy: a correction has to show up independently in
    at least two separate dictations before it is allowed to rewrite future text. One-off
    edits are usually the user changing their mind, not fixing a misrecognition.
    """
    db_path = db_path or WISPR_DB
    report = ImportReport()
    if not db_path.exists():
        _log.info("no Wispr Flow database at %s", db_path)
        return report

    pairs = _edit_pairs(db_path)
    report.edited_rows = len(pairs)

    tally: Counter[tuple[str, str]] = Counter()
    for asr_text, edited in pairs:
        report.rows_examined += 1
        for cand in miner.mine(asr_text, edited):
            tally[(cand.observed, cand.corrected)] += 1
    report.candidates = len(tally)

    for (observed, corrected), count in tally.most_common():
        if count < min_count:
            continue
        safe, why = is_safe_alias(observed, corrected, glossary.min_alias_len)
        if not safe:
            report.rejected += 1
            if len(report.rejected_samples) < 8:
                report.rejected_samples.append((observed, corrected, why))
            continue
        glossary.add(corrected, alias=observed, source="wispr:history")
        report.promoted += 1
        if len(report.samples) < 15:
            report.samples.append((observed, corrected, count))

    if report.promoted:
        glossary.save()
    return report


def writing_samples(db_path: Path | None = None, limit: int = 40) -> list[str]:
    """A sample of the user's own finished text, for style reference.

    Prefers what they edited (their actual wording) over the engine's raw output, and
    skips very short or very long entries.
    """
    db_path = db_path or WISPR_DB
    if not db_path.exists():
        return []
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=10)
    try:
        rows = conn.execute(
            "SELECT COALESCE(NULLIF(TRIM(editedText), ''), formattedText) AS t "
            "FROM History WHERE t IS NOT NULL AND LENGTH(t) BETWEEN 80 AND 400 "
            "ORDER BY LENGTH(t) DESC LIMIT ?",
            (limit,),
        ).fetchall()
    except sqlite3.Error:
        return []
    finally:
        conn.close()
    return [r[0] for r in rows if r[0]]


# Why the recorded audio is not used to "learn your voice"
# -------------------------------------------------------
# It is a reasonable thing to expect, but it does not pay off here:
#
# * The engine actually in use, Soniox, is a hosted service. There is no mechanism to
#   adapt it to one speaker's voice, so 377 MB of audio cannot influence it at all.
# * Fine-tuning Whisper locally would need a CUDA GPU, which this laptop does not have,
#   and many hours of compute.
# * Even if it succeeded, the result would only improve the *local* engine, which runs at
#   6-13 seconds per dictation and is a fallback rather than the daily path.
# * Modern speech models are already speaker-independent. Nearly all remaining errors are
#   vocabulary - names, places, product names - which a word list fixes directly and
#   instantly, with no training at all.
#
# The audio does have one good use: as an evaluation corpus. Real recordings paired with
# transcripts the user personally corrected are far better test material than reading
# scripted prompts aloud. See eval/import_wispr.py.
