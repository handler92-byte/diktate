"""Show recent dictations and latency stats from the local history."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.config import DB_PATH, GLOSSARY_PATH  # noqa: E402
from diktate.learn.store import Store  # noqa: E402

lines = 0
if GLOSSARY_PATH.exists():
    lines = len([x for x in GLOSSARY_PATH.read_text(encoding="utf-8").splitlines() if x.strip()])
print(f"glossary: {lines} terms\n")

store = Store(DB_PATH)
rows = store.recent(int(sys.argv[1]) if len(sys.argv) > 1 else 10)
print(f"{'engine':10s} {'total':>7s} {'asr':>7s} {'llm':>6s} {'how':6s} text")
print("-" * 92)
for r in reversed(rows):
    print(
        f"{r['provider'] or '?':10s} "
        f"{r['latency_total_ms'] or 0:6d}ms {r['latency_asr_ms'] or 0:6d}ms "
        f"{r['latency_llm_ms'] or 0:5d}ms {r['inject_strategy'] or '?':6s} "
        f"{(r['injected_text'] or '')[:52]!r}"
    )

stats = store.latency_percentiles(7)
if stats:
    print(f"\nlast 7 days: n={int(stats['n'])} p50={int(stats['p50'])}ms p90={int(stats['p90'])}ms")
store.close()
