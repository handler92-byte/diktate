"""Scoring metrics for the evaluation corpus.

Plain WER is not sufficient here, and can actively mislead. If a model transcribes
"Kubernetes" as "קוברנטיס" that is one substituted token - a small WER penalty - but the
output is unusable for someone dictating technical English inside Hebrew sentences. So the
headline metric is **English-term preservation**: did the terms that must stay in Latin
script actually stay there?
"""

from __future__ import annotations

import re
import sys
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from diktate.util.text import dominant_script, tokenize  # noqa: E402

_NIQQUD = re.compile("[֑-ׇ]")
_BIDI = re.compile("[‎‏‪-‮⁦-⁩]")
_PUNCT = re.compile(r"[.,!?;:'\"()\[\]{}<>/\\|`~@#$%^&*_+=–—-]")


def normalize(text: str) -> str:
    """Applied identically to hypothesis and reference before scoring."""
    text = unicodedata.normalize("NFC", text)
    text = _NIQQUD.sub("", text)
    text = _BIDI.sub("", text)
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    text = _PUNCT.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return "".join(c.lower() if c.isascii() else c for c in text)


def _levenshtein(a: list, b: list) -> int:
    if not a:
        return len(b)
    if not b:
        return len(a)
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def wer(reference: str, hypothesis: str) -> float:
    ref = tokenize(normalize(reference))
    hyp = tokenize(normalize(hypothesis))
    if not ref:
        return 0.0 if not hyp else 1.0
    return _levenshtein(ref, hyp) / len(ref)


def cer(reference: str, hypothesis: str) -> float:
    """Character error rate. More meaningful than WER for Hebrew, where a single
    prefix clitic changes an entire token."""
    ref = list(normalize(reference).replace(" ", ""))
    hyp = list(normalize(hypothesis).replace(" ", ""))
    if not ref:
        return 0.0 if not hyp else 1.0
    return _levenshtein(ref, hyp) / len(ref)


def per_script_wer(reference: str, hypothesis: str) -> dict[str, float]:
    """WER computed separately over Hebrew and Latin reference tokens.

    This is what exposes catastrophic forgetting in a Hebrew-finetuned model: excellent
    Hebrew alongside a collapsed Latin score.
    """
    out = {}
    for script in ("he", "en"):
        ref = [t for t in tokenize(normalize(reference)) if dominant_script(t) == script]
        hyp = [t for t in tokenize(normalize(hypothesis)) if dominant_script(t) == script]
        if ref:
            out[script] = _levenshtein(ref, hyp) / len(ref)
    return out


def term_preservation(hypothesis: str, english_terms: list[str]) -> tuple[int, int, list[str]]:
    """Did each required English term survive, in Latin script?

    The single most decision-relevant number in the harness.
    """
    if not english_terms:
        return 0, 0, []
    hyp = normalize(hypothesis)
    missing = [t for t in english_terms if normalize(t) not in hyp]
    return len(english_terms) - len(missing), len(english_terms), missing


def script_flip_rate(reference: str, hypothesis: str) -> float:
    """Fraction of Latin reference tokens that came back in Hebrew script.

    A direct measure of transliteration, the predicted failure mode of Hebrew-tuned Whisper.
    """
    ref_latin = [t for t in tokenize(normalize(reference)) if dominant_script(t) == "en"]
    if not ref_latin:
        return 0.0
    hyp_tokens = set(tokenize(normalize(hypothesis)))
    lost = sum(1 for t in ref_latin if t not in hyp_tokens)
    return lost / len(ref_latin)


@dataclass
class Score:
    utterance: str
    bucket: str
    candidate: str
    wer: float
    cer: float
    per_script: dict[str, float]
    terms_kept: int
    terms_total: int
    missing_terms: list[str]
    flip_rate: float
    latency_ms: int
    exact: bool
    hypothesis: str = ""
    reference: str = ""


@dataclass
class Aggregate:
    candidate: str
    n: int = 0
    wer: float = 0.0
    cer: float = 0.0
    he_wer: float = 0.0
    en_wer: float = 0.0
    terms_kept: int = 0
    terms_total: int = 0
    flip: float = 0.0
    latencies: list[int] = field(default_factory=list)
    exact: int = 0
    mixed_terms_kept: int = 0
    mixed_terms_total: int = 0

    @property
    def preservation(self) -> float:
        return self.terms_kept / self.terms_total if self.terms_total else 1.0

    @property
    def mixed_preservation(self) -> float:
        """Preservation restricted to the Hebrew+English bucket - the decision metric."""
        return (
            self.mixed_terms_kept / self.mixed_terms_total
            if self.mixed_terms_total
            else float("nan")
        )

    def percentile(self, p: float) -> float:
        if not self.latencies:
            return 0.0
        values = sorted(self.latencies)
        idx = min(len(values) - 1, max(0, int(round(p * (len(values) - 1)))))
        return float(values[idx])


def score_one(
    utterance: str,
    bucket: str,
    candidate: str,
    reference: str,
    hypothesis: str,
    english_terms: list[str],
    latency_ms: int,
) -> Score:
    kept, total, missing = term_preservation(hypothesis, english_terms)
    return Score(
        utterance=utterance,
        bucket=bucket,
        candidate=candidate,
        wer=wer(reference, hypothesis),
        cer=cer(reference, hypothesis),
        per_script=per_script_wer(reference, hypothesis),
        terms_kept=kept,
        terms_total=total,
        missing_terms=missing,
        flip_rate=script_flip_rate(reference, hypothesis),
        latency_ms=latency_ms,
        exact=normalize(reference) == normalize(hypothesis),
        hypothesis=hypothesis,
        reference=reference,
    )


def aggregate(scores: list[Score]) -> dict[str, Aggregate]:
    out: dict[str, Aggregate] = {}
    for s in scores:
        agg = out.setdefault(s.candidate, Aggregate(candidate=s.candidate))
        agg.n += 1
        agg.wer += s.wer
        agg.cer += s.cer
        agg.he_wer += s.per_script.get("he", 0.0)
        agg.en_wer += s.per_script.get("en", 0.0)
        agg.terms_kept += s.terms_kept
        agg.terms_total += s.terms_total
        agg.flip += s.flip_rate
        agg.latencies.append(s.latency_ms)
        agg.exact += int(s.exact)
        if s.bucket == "he_en_mixed":
            agg.mixed_terms_kept += s.terms_kept
            agg.mixed_terms_total += s.terms_total
    for agg in out.values():
        if agg.n:
            agg.wer /= agg.n
            agg.cer /= agg.n
            agg.he_wer /= agg.n
            agg.en_wer /= agg.n
            agg.flip /= agg.n
    return out


def verdict(agg: Aggregate) -> str:
    """The decision rule, fixed in advance so results cannot be rationalised afterwards."""
    mixed = agg.mixed_preservation
    p90 = agg.percentile(0.9)
    if mixed == mixed and mixed >= 0.90 and p90 <= 900:
        return "SHIP as primary (mixed-language preservation >=90%, p90 <=900ms)"
    if mixed == mixed and mixed < 0.70:
        return "REJECT for general use (loses >30% of English terms in Hebrew sentences)"
    if p90 > 2500:
        return "OFFLINE FALLBACK ONLY (p90 >2.5s)"
    return "USABLE, but not clearly better than the alternatives"


def render_table(aggs: dict[str, Aggregate]) -> str:
    rows = sorted(
        aggs.values(),
        key=lambda a: (-(a.mixed_preservation if a.mixed_preservation == a.mixed_preservation else -1),
                       a.wer),
    )
    head = (
        f"| {'candidate':34s} | WER  | CER  | he WER | en WER | terms | mixed | flip | "
        f"p50 ms | p90 ms |"
    )
    sep = "|" + "-" * 36 + "|------|------|--------|--------|-------|-------|------|--------|--------|"
    lines = [head, sep]
    for a in rows:
        mixed = a.mixed_preservation
        mixed_s = f"{mixed:.0%}" if mixed == mixed else "  -  "
        lines.append(
            f"| {a.candidate:34s} | {a.wer:.3f}| {a.cer:.3f}| {a.he_wer:6.3f} | {a.en_wer:6.3f} "
            f"| {a.preservation:5.0%} | {mixed_s:5s} | {a.flip:.2f} "
            f"| {a.percentile(0.5):6.0f} | {a.percentile(0.9):6.0f} |"
        )
    return "\n".join(lines)
