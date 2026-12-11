"""Diagnostics for the two issues reported: history not visible, and lost spaces."""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402

print("=== database ===")
db = cfgmod.DB_PATH
print(f"path: {db}")
print(f"exists: {db.exists()}  size: {db.stat().st_size if db.exists() else 0} bytes")
conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
try:
    tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    print(f"tables: {tables}")
    n = conn.execute("SELECT COUNT(*) FROM dictation").fetchone()[0]
    print(f"dictation rows: {n}")
    if n:
        print("\nmost recent:")
        for r in conn.execute(
            "SELECT provider, latency_total_ms, asr_text, injected_text "
            "FROM dictation ORDER BY id DESC LIMIT 3"
        ):
            print(f"  provider={r[0]} total={r[1]}ms")
            print(f"    asr      : {r[2]!r}")
            print(f"    injected : {r[3]!r}")
finally:
    conn.close()

print("\n=== spacing through the pipeline ===")
cfg, _ = cfgmod.load()
gloss = Glossary(cfgmod.GLOSSARY_PATH)

SAMPLES = [
    "Hello there. How are you today?",
    "This is one sentence. And um this is another one.",
    "First point. Uh second point. Third point.",
    "I think so. Um, do you agree?",
    "Testing one. Testing two. Testing three.",
    "It works.But there is no space here.",
]

for s in SAMPLES:
    out = pipeline.run(s, gloss, cfg.post, cfg.inject).text
    lost = out.count(".") and any(
        out[i + 1].isalnum()
        for i, c in enumerate(out[:-1])
        if c == "." and i + 1 < len(out)
    )
    flag = "  <-- MISSING SPACE" if lost else ""
    print(f"  in : {s!r}")
    print(f"  out: {out!r}{flag}")

print("\n=== filler stripping in isolation ===")
from diktate.post.pipeline import _strip_fillers  # noqa: E402

for s in ["This is one sentence. And um this is another one.",
          "First. Uh second.",
          "I think so. Um, do you agree?"]:
    out, n = _strip_fillers(s, cfg.post.fillers_en)
    print(f"  {s!r}\n    -> {out!r}  ({n} removed)")
