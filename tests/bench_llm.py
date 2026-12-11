"""Measure the real cost of the Claude cleanup pass, to set a defensible timeout.

The first run pays for an empty prompt cache; later runs show the steady state you would
actually live with.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate.post.llm import LlmFormatter  # noqa: E402

SAMPLES = [
    "so um i think we should deploy the kubernetes cluster tomorrow and uh send the invoice",
    "can you send me the updated figures before the end of the day please",
    "צריך לעשות deploy ל-Kubernetes לפני שאני שולח את ה-PR",
    "hi just checking whether we are still on for tomorrow at ten",
]

cfg, _ = cfgmod.load()
cfg.llm.timeout_ms = 15000        # generous, so we measure rather than truncate

llm = LlmFormatter(cfg.llm)
ok, reason = llm.available()
if not ok:
    print(f"SKIP: {reason}")
    sys.exit(0)

print(f"model: {cfg.llm.model}\n")
llm.warmup()

timings = []
for round_no in range(2):
    label = "cold cache" if round_no == 0 else "warm cache"
    print(f"--- {label} ---")
    for text in SAMPLES:
        t0 = time.perf_counter()
        out, elapsed, note = llm.format(text, ("Kubernetes", "Shutfim", "Bituach Leumi"))
        wall = int((time.perf_counter() - t0) * 1000)
        if round_no == 1:
            timings.append(wall)
        changed = "changed" if out != text else "UNCHANGED"
        print(f"  {wall:5d} ms  {note:22s} {changed}")
        print(f"         -> {out[:78]!r}")
    print()

if timings:
    ordered = sorted(timings)
    p50 = ordered[len(ordered) // 2]
    p90 = ordered[min(len(ordered) - 1, int(0.9 * (len(ordered) - 1)))]
    worst = ordered[-1]
    print(f"steady state: p50 {p50} ms, p90 {p90} ms, max {worst} ms")
    print(f"\nSuggested llm.timeout_ms: {int(worst * 1.4 // 100 * 100)}")
    print("(Soniox adds ~1.2s before this, so total = that plus the figures above.)")
