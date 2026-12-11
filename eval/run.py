"""Run the evaluation corpus through every available engine and score the results.

Candidates are instantiated through the same AsrProvider interface the daemon uses, so a
result here transfers directly to a config change - the harness is a client of production
code, not a parallel implementation.

Usage:
    python eval/run.py                     # every candidate that is configured
    python eval/run.py --only soniox,groq
    python eval/run.py --repeats 3
"""

from __future__ import annotations

import json
import sys
import time
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

import score as scoring  # noqa: E402

from diktate import config as cfgmod  # noqa: E402
from diktate.asr.base import AsrRequest, AsrUnavailable  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "corpus"
RESULTS = Path(__file__).resolve().parent / "results.jsonl"
REPORT = Path(__file__).resolve().parent / "report.md"


def build_candidates(cfg: cfgmod.Config, only: set[str] | None):
    """(label, provider, request-overrides) for every engine worth measuring."""
    from diktate.asr.groq import GroqProvider
    from diktate.asr.local_fw import FasterWhisperProvider
    from diktate.asr.soniox import SonioxProvider
    from diktate.config import GroqConfig, LocalFwConfig

    hints = ("en", "he")
    out = []

    soniox = f"soniox/{cfg.asr.soniox.model}"
    out.append((soniox, SonioxProvider(cfg.asr.soniox, hints), {"glossary": False}))
    out.append((f"{soniox}+glossary", SonioxProvider(cfg.asr.soniox, hints), {"glossary": True}))

    for model in ("whisper-large-v3", "whisper-large-v3-turbo"):
        gcfg = GroqConfig(model=model)
        out.append((f"groq/{model}", GroqProvider(gcfg, hints), {"glossary": False}))
    out.append(
        ("groq/whisper-large-v3+prompt", GroqProvider(GroqConfig(model="whisper-large-v3"), hints),
         {"glossary": True})
    )

    out.append(
        ("local/large-v3-turbo auto", FasterWhisperProvider(LocalFwConfig(), hints),
         {"glossary": True})
    )
    out.append(
        ("local/large-v3-turbo he", FasterWhisperProvider(LocalFwConfig(), ("he",)),
         {"glossary": True})
    )
    # The model the whole Hebrew question hangs on. Its own card warns that English was
    # degraded during fine-tuning; this is where that gets measured rather than assumed.
    out.append(
        ("local/ivrit-ai-turbo he",
         FasterWhisperProvider(LocalFwConfig(model="ivrit-ai/whisper-large-v3-turbo-ct2"), ("he",)),
         {"glossary": True})
    )

    if only:
        out = [c for c in out if any(key in c[0] for key in only)]
    return out


def load_corpus() -> list[dict]:
    items = []
    for wav_path in sorted(CORPUS.glob("*.wav")):
        stem = wav_path.stem
        ref = CORPUS / f"{stem}.ref.txt"
        meta = CORPUS / f"{stem}.meta.json"
        if not ref.exists():
            continue
        info = json.loads(meta.read_text(encoding="utf-8")) if meta.exists() else {}
        with wave.open(str(wav_path), "rb") as wf:
            pcm = wf.readframes(wf.getnframes())
        items.append(
            {
                "id": stem,
                "pcm": pcm,
                "reference": ref.read_text(encoding="utf-8").strip(),
                "bucket": info.get("bucket", "unknown"),
                "english_terms": info.get("english_terms", []),
            }
        )
    return items


def transcribe(provider, pcm: bytes, req: AsrRequest, realtime: bool = True) -> tuple[str, int]:
    """Batch or streaming, measured the same way.

    `realtime=False` streams at 8x speed, which shortens a long corpus without outrunning
    the server. Streaming with no pacing at all silently truncates the transcript: a
    realtime endpoint is still working through its buffer when finalisation arrives, so
    only the opening of each utterance comes back. Latency figures are meaningless in this
    mode; accuracy is not affected.
    """
    started = time.perf_counter()
    if provider.supports_streaming:
        session = provider.open(req)
        chunk = 512 * 2                       # 32 ms of audio
        per_chunk = 0.032 if realtime else 0.004
        for i in range(0, len(pcm), chunk):
            session.feed(pcm[i : i + chunk])
            time.sleep(per_chunk)
        if not realtime:
            # Let the server drain its backlog before asking it to finalise.
            time.sleep(min(3.0, len(pcm) / 2 / 16000 * 0.15))
        started = time.perf_counter()   # latency is measured from end of speech
        result = session.finalize()
    else:
        result = provider.transcribe(pcm, req)
    return result.text, int((time.perf_counter() - started) * 1000)


def main() -> int:
    args = sys.argv[1:]
    only = None
    if "--only" in args:
        only = set(args[args.index("--only") + 1].split(","))
    repeats = int(args[args.index("--repeats") + 1]) if "--repeats" in args else 3
    realtime = "--fast" not in args
    buckets = set(args[args.index("--bucket") + 1].split(",")) if "--bucket" in args else None

    corpus = load_corpus()
    if buckets:
        corpus = [c for c in corpus if c["bucket"] in buckets]
    if not corpus:
        print(f"No corpus found in {CORPUS}. Record one first:\n  python eval/record.py")
        return 1

    cfg, _ = cfgmod.load()
    glossary = Glossary(cfgmod.GLOSSARY_PATH)
    candidates = build_candidates(cfg, only)

    print(f"{len(corpus)} utterances x {len(candidates)} candidates, {repeats} repeats\n")

    scores: list[scoring.Score] = []
    with RESULTS.open("w", encoding="utf-8") as fh:
        for label, provider, opts in candidates:
            ok, reason = provider.available()
            if not ok:
                print(f"SKIP {label}: {reason}")
                continue
            print(f"\n=== {label} ===")
            try:
                provider.warmup()
            except Exception as exc:
                print(f"  warmup failed: {exc}")
                continue

            for item in corpus:
                terms = glossary.terms_for(provider.name) if opts["glossary"] else ()
                req = AsrRequest(language_hints=provider.language_hints, glossary_terms=terms)

                timings, text = [], ""
                failed = None
                for r in range(repeats):
                    try:
                        text, ms = transcribe(provider, item["pcm"], req, realtime)
                        if r > 0:            # discard the warm-up run
                            timings.append(ms)
                    except AsrUnavailable as exc:
                        failed = str(exc)
                        break
                    except Exception as exc:
                        failed = repr(exc)
                        break

                if failed:
                    print(f"  {item['id']} FAILED: {failed[:80]}")
                    continue

                latency = sorted(timings)[len(timings) // 2] if timings else 0
                s = scoring.score_one(
                    utterance=item["id"], bucket=item["bucket"], candidate=label,
                    reference=item["reference"], hypothesis=text,
                    english_terms=item["english_terms"], latency_ms=latency,
                )
                scores.append(s)
                fh.write(json.dumps({
                    "candidate": label, "utterance": s.utterance, "bucket": s.bucket,
                    "reference": s.reference, "hypothesis": s.hypothesis,
                    "wer": s.wer, "cer": s.cer, "per_script": s.per_script,
                    "terms_kept": s.terms_kept, "terms_total": s.terms_total,
                    "missing_terms": s.missing_terms, "flip_rate": s.flip_rate,
                    "latency_ms": s.latency_ms,
                }, ensure_ascii=False) + "\n")

                flag = "" if not s.missing_terms else f"  LOST: {', '.join(s.missing_terms)}"
                print(f"  {s.utterance} [{s.bucket:12s}] WER {s.wer:.2f} {latency:5d}ms{flag}")

            try:
                provider.close()
            except Exception:
                pass

    if not scores:
        print("\nNo results. Check API keys with: python -m diktate --check")
        return 1

    aggs = scoring.aggregate(scores)
    table = scoring.render_table(aggs)

    lines = ["# Diktate engine evaluation", "",
             f"{len(corpus)} utterances, {repeats} repeats, median latency.", "",
             "`mixed` is the share of English terms preserved in Latin script inside Hebrew",
             "sentences - the metric that decides which engine to ship.", "", table, "", "## Verdicts", ""]
    for label, agg in sorted(aggs.items()):
        lines.append(f"- **{label}** - {scoring.verdict(agg)}")

    report = "\n".join(lines)
    REPORT.write_text(report, encoding="utf-8")
    print("\n" + table)
    print("\nVerdicts:")
    for label, agg in sorted(aggs.items()):
        print(f"  {label}: {scoring.verdict(agg)}")
    print(f"\nwrote {REPORT} and {RESULTS}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
