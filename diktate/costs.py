"""Estimate what Diktate actually costs, from recorded usage.

Prices are hard-coded and will drift. They are stated per unit below so they can be
checked against the providers' pricing pages.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Soniox realtime streaming, per hour of audio. Async (batch) is $0.10.
SONIOX_PER_HOUR = 0.12
# Groq whisper-large-v3, per hour. Note Groq bills a 10-second minimum per request.
GROQ_PER_HOUR = 0.111
GROQ_MIN_SECONDS = 10

# Claude Haiku 4.5, per million tokens.
LLM_INPUT_PER_MTOK = 1.00
LLM_OUTPUT_PER_MTOK = 5.00
LLM_CACHE_READ_MULTIPLIER = 0.10

# The system prompt plus vocabulary sent with every cleanup call. Stable across calls, so
# it is served from the prompt cache after the first request in each 5-minute window.
LLM_SYSTEM_TOKENS = 700
# Hebrew packs fewer characters per token than English; this is a blended estimate.
CHARS_PER_TOKEN = 3.2


@dataclass
class Usage:
    dictations: int = 0
    audio_seconds: float = 0.0
    billed_seconds: dict[str, float] = None
    llm_calls: int = 0
    llm_in_chars: int = 0
    llm_out_chars: int = 0
    by_provider: dict[str, int] = None
    days_span: float = 0.0

    def __post_init__(self):
        if self.billed_seconds is None:
            self.billed_seconds = {}
        if self.by_provider is None:
            self.by_provider = {}


def collect(db_path: Path, days: int = 30) -> Usage:
    usage = Usage()
    if not db_path.exists():
        return usage

    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        rows = conn.execute(
            "SELECT provider, audio_ms, latency_llm_ms, asr_text, injected_text, ts_utc "
            "FROM dictation WHERE ts_utc >= ?",
            (cutoff,),
        ).fetchall()
    except sqlite3.Error:
        return usage
    finally:
        conn.close()

    stamps = []
    for provider, audio_ms, llm_ms, asr_text, injected, ts in rows:
        provider = provider or "unknown"
        seconds = (audio_ms or 0) / 1000.0
        usage.dictations += 1
        usage.audio_seconds += seconds
        usage.by_provider[provider] = usage.by_provider.get(provider, 0) + 1

        billed = seconds
        if provider == "groq":
            billed = max(seconds, GROQ_MIN_SECONDS)
        usage.billed_seconds[provider] = usage.billed_seconds.get(provider, 0.0) + billed

        if llm_ms:
            usage.llm_calls += 1
            usage.llm_in_chars += len(asr_text or "")
            usage.llm_out_chars += len(injected or "")
        if ts:
            stamps.append(ts)

    if len(stamps) >= 2:
        try:
            first = datetime.fromisoformat(min(stamps))
            last = datetime.fromisoformat(max(stamps))
            usage.days_span = max((last - first).total_seconds() / 86400.0, 0.0)
        except ValueError:
            pass
    return usage


def price(usage: Usage) -> dict[str, float]:
    out: dict[str, float] = {}
    for provider, seconds in usage.billed_seconds.items():
        hours = seconds / 3600.0
        if provider == "soniox":
            out["soniox"] = hours * SONIOX_PER_HOUR
        elif provider == "groq":
            out["groq"] = hours * GROQ_PER_HOUR
        else:
            out.setdefault("local (free)", 0.0)

    if usage.llm_calls:
        transcript_tokens = usage.llm_in_chars / CHARS_PER_TOKEN
        output_tokens = usage.llm_out_chars / CHARS_PER_TOKEN
        # Assume the system prompt is a cache hit on all but roughly one call in four.
        cached = usage.llm_calls * 0.75
        uncached = usage.llm_calls - cached
        system_tokens = (
            uncached * LLM_SYSTEM_TOKENS
            + cached * LLM_SYSTEM_TOKENS * LLM_CACHE_READ_MULTIPLIER
        )
        out["claude cleanup"] = (
            (system_tokens + transcript_tokens) / 1_000_000 * LLM_INPUT_PER_MTOK
            + output_tokens / 1_000_000 * LLM_OUTPUT_PER_MTOK
        )
    return out


def report(db_path: Path, days: int = 30) -> str:
    usage = collect(db_path, days)
    if not usage.dictations:
        return (
            "No dictations recorded yet.\n"
            "Dictate a few times, then run this again for a cost estimate."
        )

    costs = price(usage)
    total = sum(costs.values())
    minutes = usage.audio_seconds / 60.0

    lines = [
        f"Usage over the last {days} days",
        "=" * 46,
        f"  dictations      {usage.dictations}",
        f"  speech recorded {minutes:.1f} minutes ({usage.audio_seconds / 3600:.2f} hours)",
        f"  average length  {usage.audio_seconds / usage.dictations:.1f} seconds",
        f"  cleanup calls   {usage.llm_calls}",
        "",
        "  by engine:",
    ]
    for provider, n in sorted(usage.by_provider.items(), key=lambda kv: -kv[1]):
        lines.append(f"    {provider:12s} {n:5d} dictations")

    lines += ["", "Cost so far", "-" * 46]
    for label, amount in sorted(costs.items(), key=lambda kv: -kv[1]):
        lines.append(f"  {label:16s} ${amount:7.4f}")
    lines.append(f"  {'TOTAL':16s} ${total:7.4f}")

    # Project forward using the observed daily rate.
    span = usage.days_span if usage.days_span >= 0.5 else None
    lines += ["", "Projected", "-" * 46]
    if span:
        per_day = total / span
        lines.append(f"  measured over {span:.1f} days of real use")
        lines.append(f"  per day         ${per_day:7.4f}")
        lines.append(f"  per month       ${per_day * 30:7.2f}")
        saving = 15.0 - per_day * 30
        if saving > 0:
            lines.append("")
            lines.append(f"  Wispr Flow was about $15/month, so roughly ${saving:.2f}/month saved.")
    else:
        lines.append("  Not enough history yet to project a monthly figure.")
        lines.append("  Dictate normally for a day or two, then run this again.")

    lines += [
        "",
        "Check the authoritative numbers at:",
        "  Soniox    https://console.soniox.com  (Usage / Billing)",
        "  Anthropic https://console.anthropic.com/settings/usage",
        "",
        "Prices used: Soniox realtime $0.12/hr of audio; Claude Haiku 4.5 $1/$5 per",
        "million input/output tokens. Verify against the providers if they change.",
    ]
    return "\n".join(lines)
