"""Compare cleanup models on real dictation cases: quality, latency, cost.

Sonnet 5 defaults to adaptive thinking when the `thinking` parameter is omitted, so a bare
model swap would add seconds to every dictation. This measures it configured correctly -
thinking disabled, low effort - which is what the task actually needs.
"""

import sys
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate.post.llm import LlmFormatter  # noqa: E402

# (spoken, must appear, must NOT appear)
CASES = [
    ("send the invoice on Tuesday, sorry, on Wednesday", ["Wednesday"], ["Tuesday"]),
    ("call David, I mean Daniel, about the contract", ["Daniel"], ["David"]),
    ("the the report is is ready", ["report", "ready"], ["the the", "is is"]),
    ("I think we should, no wait, let's just postpone it to next week",
     ["postpone"], ["no wait"]),
    ("it costs fifty, actually sixty shekels", ["sixty"], ["fifty"]),
    ("so um i think we should um deploy it tomorrow", ["deploy"], ["um "]),
    ("Please send the updated figures before the end of the day.",
     ["figures"], []),
    ("צריך לעשות deploy ל-Kubernetes לפני שאני שולח את ה-PR",
     ["deploy", "Kubernetes", "PR"], []),
    ("תשלח לי את זה מחר, סליחה, מחרתיים", ["מחרתיים"], []),
]

PRICES = {  # $ per million tokens (input, output)
    "claude-haiku-4-5": (1.00, 5.00),
    "claude-sonnet-5": (2.00, 10.00),
}

base, _ = cfgmod.load()

CANDIDATES = [
    ("claude-haiku-4-5  (current)", "claude-haiku-4-5", "disabled", "low"),
    ("claude-sonnet-5   effort=high", "claude-sonnet-5", "disabled", "high"),
]

results = {}
for label, model, thinking, effort in CANDIDATES:
    cfg = replace(base.llm, model=model, thinking=thinking, effort=effort, timeout_ms=60000)
    llm = LlmFormatter(cfg)
    ok, reason = llm.available()
    if not ok:
        print(f"SKIP {label}: {reason}")
        continue
    llm.warmup()

    print(f"\n=== {label} ===")
    times, passed = [], 0
    for spoken, must, must_not in CASES:
        t0 = time.perf_counter()
        out, ms, note = llm.format(spoken, ("Kubernetes", "Shutfim"))
        wall = int((time.perf_counter() - t0) * 1000)
        low = out.lower()
        good = (all(w.lower() in low for w in must)
                and not any(w.lower() in low for w in must_not)
                and note == "ok")
        passed += good
        times.append(wall)
        print(f"  {'ok ' if good else 'BAD'} {wall:5d}ms  {out[:66]!r}")
    med = sorted(times)[len(times) // 2]
    results[label] = (passed, len(CASES), med, max(times), model)

print("\n" + "=" * 74)
print(f"{'model':34s} {'correct':>8s} {'median':>9s} {'worst':>8s} {'$/month':>9s}")
print("-" * 74)
for label, (passed, total, med, worst, model) in results.items():
    # 438 cleanup calls/month measured; ~600 in, ~80 out tokens per call.
    pin, pout = PRICES[model]
    monthly = 438 * (600 * pin + 80 * pout) / 1_000_000
    print(f"{label:34s} {passed:>4d}/{total:<3d} {med:>7d}ms {worst:>6d}ms {monthly:>8.2f}$")
