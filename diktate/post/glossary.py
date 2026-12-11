"""The user's vocabulary: proper nouns, jargon, and learned corrections.

Stored as a hand-editable JSONL file that is hot-reloaded when its mtime changes, so the
user can fix a stubborn word in a text editor without restarting the daemon.

Each term is fed back to the speech engine to bias decoding, and its aliases are also
applied as a deterministic find-and-replace afterwards. Belt and braces: biasing raises the
prior, the replacement catches what biasing misses.

Term budgets differ wildly between engines (Soniox ~8000 tokens, Groq a hard 224, local
whisper degrades past a few dozen), so `terms_for` is provider-aware rather than returning
one flat list.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from rapidfuzz import fuzz

from ..util import logging as log
from ..util.text import dominant_script

_log = log.get("glossary")

_BUDGETS = {"soniox": 200, "groq": 30, "local_fw": 40, "local_ov": 40}

_MIN_ALIAS_SIMILARITY = 45.0

# Ordinary grammatical words. A "correction" that merely adds, drops or re-cases one of
# these is a sentence-boundary artefact, not a vocabulary fix - the user split or joined a
# sentence while editing. Learning it would rewrite ordinary prose: "I told him and you
# agreed" must never become "I told him You agreed".
_FUNCTION_WORDS = {
    "a", "an", "and", "as", "at", "be", "but", "by", "do", "for", "from", "he", "her",
    "his", "i", "if", "in", "is", "it", "its", "me", "my", "no", "not", "of", "on", "or",
    "our", "she", "so", "that", "the", "their", "them", "then", "there", "they", "this",
    "to", "too", "up", "us", "was", "we", "were", "what", "when", "which", "who", "will",
    "with", "you", "your",
    # Hebrew equivalents
    "אני", "אתה", "את", "הוא", "היא", "אנחנו", "הם", "של", "עם", "זה", "לא", "כן", "גם",
}


def _strip_function_words(tokens: list[str]) -> list[str]:
    out = list(tokens)
    while out and out[0].lower() in _FUNCTION_WORDS:
        out.pop(0)
    while out and out[-1].lower() in _FUNCTION_WORDS:
        out.pop()
    return out


def is_safe_alias(alias: str, term: str, min_len: int = 4) -> tuple[bool, str]:
    """Decide whether `alias` may be blind-replaced with `term` in arbitrary text.

    Auto-replacement is destructive and silent, so the bar is high. Two failure shapes
    show up repeatedly in real correction data:

    * The alias is a shorter, legitimate word that happens to be contained in the term -
      "drive" inside "onedrive", "window" inside "windows". Replacing those would rewrite
      ordinary English. The reverse direction ("Superland" inside "Superlander") is fine,
      because the longer alias is the over-transcription.
    * The pair is not a misrecognition at all - "Sarah" -> "David" is two different names
      that some heuristic wrongly paired up.

    Rejected aliases are dropped, but the term itself is kept: it still biases the speech
    engine, it just never triggers a find-and-replace.
    """
    alias, term = alias.strip(), term.strip()
    if not alias or not term:
        return False, "empty"
    if alias.lower() == term.lower():
        return False, "identical"
    if len(alias) < min_len:
        return False, f"too short (<{min_len})"

    a_low, t_low = alias.lower(), term.lower()

    # Never learn a replacement whose target is a bare grammatical word: substituting
    # "You" or "The" into arbitrary text is destructive no matter what triggered it.
    if t_low in _FUNCTION_WORDS:
        return False, "target is an ordinary grammatical word"

    # If the two differ only by leading or trailing grammatical words, the user was
    # re-splitting a sentence rather than correcting a misheard term.
    a_core = _strip_function_words(a_low.split())
    t_core = _strip_function_words(t_low.split())
    if a_core == t_core and a_core:
        return False, "differs only by grammatical words (sentence edit, not a term)"

    if a_low in t_low:
        return False, "alias is a substring of the term (would rewrite ordinary words)"

    if dominant_script(alias) != dominant_script(term):
        # Cross-script: orthographic similarity is meaningless, so judge by shape. A
        # transliteration keeps roughly comparable length.
        ratio = len(alias) / len(term)
        if 0.4 <= ratio <= 2.5:
            return True, ""
        return False, "cross-script but not transliteration-shaped"

    if t_low in a_low:
        return True, ""       # over-transcription, e.g. Superlander -> Superland

    similarity = fuzz.ratio(a_low, t_low)
    if similarity < _MIN_ALIAS_SIMILARITY:
        return False, f"too dissimilar ({similarity:.0f}%) - likely not a misrecognition"
    return True, ""


@dataclass
class Term:
    term: str
    aliases: list[str] = field(default_factory=list)
    lang: str = ""
    weight: float = 1.0
    hits: int = 0
    source: str = "manual"

    def to_json(self) -> dict:
        return {
            "term": self.term,
            "aliases": self.aliases,
            "lang": self.lang or dominant_script(self.term),
            "weight": round(self.weight, 3),
            "hits": self.hits,
            "source": self.source,
        }

    @classmethod
    def from_json(cls, d: dict) -> "Term":
        return cls(
            term=d["term"],
            aliases=list(d.get("aliases") or []),
            lang=d.get("lang", ""),
            weight=float(d.get("weight", 1.0)),
            hits=int(d.get("hits", 0)),
            source=d.get("source", "manual"),
        )


class Glossary:
    def __init__(self, path: Path, min_alias_len: int = 4, max_weight: float = 5.0):
        self.path = path
        self.min_alias_len = min_alias_len
        self.max_weight = max_weight
        self._terms: dict[str, Term] = {}
        self._mtime = 0.0
        self._dirty = False
        self._lock = threading.Lock()
        self._alias_re: re.Pattern | None = None
        self._alias_map: dict[str, str] = {}
        self.reload(force=True)

    # -- persistence --------------------------------------------------------

    def reload(self, force: bool = False) -> bool:
        try:
            mtime = self.path.stat().st_mtime if self.path.exists() else 0.0
        except OSError:
            mtime = 0.0
        if not force and mtime == self._mtime:
            return False

        terms: dict[str, Term] = {}
        if self.path.exists():
            try:
                for lineno, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    try:
                        t = Term.from_json(json.loads(line))
                        terms[t.term.lower()] = t
                    except Exception as exc:
                        _log.warning("glossary line %d ignored: %s", lineno, exc)
            except OSError as exc:
                _log.warning("could not read glossary: %s", exc)

        with self._lock:
            self._terms = terms
            self._mtime = mtime
            self._dirty = False
            self._rebuild_alias_index()
        _log.info("glossary loaded: %d terms", len(terms))
        return True

    @property
    def dirty(self) -> bool:
        """True if terms were added or changed since the last load or save."""
        return self._dirty

    def save(self, force: bool = False) -> None:
        """Persist the vocabulary.

        Refuses to write an empty list over a file that has content. Without this guard a
        single bad load - the file briefly missing, a permissions blip - silently destroys
        the user's accumulated vocabulary on the next clean shutdown, which is exactly how
        15 hard-won terms were lost once already.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            if not self._terms and not force and self.path.exists():
                try:
                    existing = self.path.stat().st_size
                except OSError:
                    existing = 0
                if existing > 0:
                    _log.warning(
                        "refusing to overwrite %d bytes of vocabulary with an empty list; "
                        "pass force=True to clear it deliberately", existing,
                    )
                    return
            ordered = sorted(self._terms.values(), key=lambda t: (-t.weight, t.term.lower()))
            body = "\n".join(json.dumps(t.to_json(), ensure_ascii=False) for t in ordered)
        tmp = self.path.with_suffix(".jsonl.tmp")
        tmp.write_text(body + ("\n" if body else ""), encoding="utf-8")
        tmp.replace(self.path)
        self._dirty = False
        try:
            self._mtime = self.path.stat().st_mtime
        except OSError:
            pass

    # -- mutation -----------------------------------------------------------

    def add(self, term: str, alias: str | None = None, source: str = "manual") -> Term:
        key = term.lower()
        with self._lock:
            existing = self._terms.get(key)
            if existing is None:
                existing = Term(term=term, lang=dominant_script(term), source=source)
                self._terms[key] = existing
            else:
                existing.weight = min(existing.weight + 0.5, self.max_weight)
            self._dirty = True
            if alias and alias not in existing.aliases:
                safe, reason = is_safe_alias(alias, term, self.min_alias_len)
                if safe:
                    existing.aliases.append(alias)
                else:
                    # Keep the term (it still biases the engine), drop the replacement.
                    _log.info("alias %r -> %r rejected: %s", alias, term, reason)
            self._rebuild_alias_index()
        return existing

    def remove(self, term: str) -> bool:
        with self._lock:
            gone = self._terms.pop(term.lower(), None) is not None
            if gone:
                self._rebuild_alias_index()
        return gone

    def note_hits(self, text: str) -> None:
        """Bump usage counts for terms that appeared in a transcript."""
        low = text.lower()
        with self._lock:
            for key, term in self._terms.items():
                if key in low:
                    term.hits += 1

    def decay(self, factor: float = 0.98) -> int:
        """Age out terms that stopped being useful, so the glossary cannot grow forever."""
        dropped = []
        with self._lock:
            for key, term in list(self._terms.items()):
                if term.source == "manual":
                    continue
                term.weight *= factor
                if term.weight < 0.5:
                    dropped.append(key)
                    del self._terms[key]
            if dropped:
                self._rebuild_alias_index()
        return len(dropped)

    # -- lookups ------------------------------------------------------------

    def __len__(self) -> int:
        return len(self._terms)

    def all_terms(self) -> list[Term]:
        with self._lock:
            return sorted(self._terms.values(), key=lambda t: (-t.weight, t.term.lower()))

    def terms_for(self, provider: str, budget: int | None = None) -> tuple[str, ...]:
        limit = budget if budget is not None else _BUDGETS.get(provider, 40)
        return tuple(t.term for t in self.all_terms()[:limit])

    def _rebuild_alias_index(self) -> None:
        """Compile one regex over all aliases. Caller must hold the lock."""
        mapping: dict[str, str] = {}
        for term in self._terms.values():
            for alias in term.aliases:
                if len(alias) >= self.min_alias_len:
                    mapping[alias.lower()] = term.term
        self._alias_map = mapping
        if not mapping:
            self._alias_re = None
            return
        # Longest first so "merbil example" wins over "merbil".
        pattern = "|".join(re.escape(a) for a in sorted(mapping, key=len, reverse=True))
        self._alias_re = re.compile(rf"(?<!\w)({pattern})(?!\w)", re.IGNORECASE)

    def apply_aliases(self, text: str) -> tuple[str, int]:
        """Replace known misrecognitions. Returns (text, replacements_made)."""
        with self._lock:
            regex, mapping = self._alias_re, dict(self._alias_map)
        if regex is None or not text:
            return text, 0
        count = 0

        def _sub(match: re.Match) -> str:
            nonlocal count
            replacement = mapping.get(match.group(1).lower())
            if replacement is None:
                return match.group(0)
            count += 1
            return replacement

        return regex.sub(_sub, text), count


def seed_from_wispr(db_path: Path, glossary: Glossary, include_snippets: bool = False) -> int:
    """Import the user's vocabulary from a Wispr Flow install.

    Those entries are weeks of the user's own corrections and worth carrying over. Opened
    read-only; we never write to their database.

    Rows with ``source='default'`` are skipped - those are Wispr's shipped built-ins
    (including their own referral link), not anything the user taught it.
    """
    import sqlite3

    if not db_path.exists():
        _log.info("no Wispr Flow database at %s", db_path)
        return 0

    try:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error as exc:
        _log.warning("could not open Wispr database: %s", exc)
        return 0

    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(Dictionary)")}
        if "phrase" not in cols:
            _log.warning("unexpected Wispr Dictionary schema; skipping seed")
            return 0
        wanted = [
            c for c in
            ("phrase", "replacement", "source", "observedSource",
             "isSnippet", "isDeleted", "frequencyUsed")
            if c in cols
        ]
        rows = conn.execute(f"SELECT {', '.join(wanted)} FROM Dictionary").fetchall()
    except sqlite3.Error as exc:
        _log.warning("could not read Wispr Dictionary: %s", exc)
        return 0
    finally:
        conn.close()

    added = skipped = 0
    for row in rows:
        rec = dict(zip(wanted, row))
        if rec.get("isDeleted"):
            skipped += 1
            continue

        origin = (rec.get("source") or "unknown").strip()
        if origin == "default":
            skipped += 1          # Wispr's built-ins, not the user's vocabulary
            continue

        phrase = (rec.get("phrase") or "").strip()
        if not phrase:
            skipped += 1
            continue

        replacement = (rec.get("replacement") or "").strip()
        observed = (rec.get("observedSource") or "").strip()

        if rec.get("isSnippet") or replacement:
            # Text expansion (trigger -> expansion) rather than vocabulary.
            if not include_snippets:
                skipped += 1
                continue
            term = glossary.add(replacement or phrase, alias=phrase, source=f"wispr:{origin}")
        else:
            # A proper noun, optionally with the misrecognition that produced it.
            term = glossary.add(phrase, alias=observed or None, source=f"wispr:{origin}")

        freq = rec.get("frequencyUsed") or 0
        if freq:
            term.hits = int(freq)
            term.weight = min(term.weight + min(freq / 20.0, 2.0), glossary.max_weight)
        added += 1

    glossary.save()
    _log.info("seeded %d entries from Wispr Flow (%d skipped)", added, skipped)
    return added
