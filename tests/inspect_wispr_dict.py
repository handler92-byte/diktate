"""Read-only look at Wispr Flow's Dictionary table, to confirm the seeding schema."""

import os
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

db = Path(os.environ["APPDATA"]) / "Wispr Flow" / "flow.sqlite"
print("db:", db, "exists:", db.exists())
if not db.exists():
    sys.exit(0)

conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=5.0)
try:
    cols = list(conn.execute("PRAGMA table_info(Dictionary)"))
    print("\nDictionary columns:")
    for c in cols:
        print(f"  {c[1]:24s} {c[2]}")

    n = conn.execute("SELECT COUNT(*) FROM Dictionary").fetchone()[0]
    print(f"\nrow count: {n}")

    names = [c[1] for c in cols]
    keep = [c for c in ("phrase", "replacement", "source", "observedSource", "frequency")
            if c in names]
    print(f"\nsample rows ({', '.join(keep)}):")
    q = f"SELECT {', '.join(keep)} FROM Dictionary LIMIT 15"
    for row in conn.execute(q):
        print("  ", tuple(row))

    if "source" in names:
        print("\nby source:")
        for src, cnt in conn.execute(
            "SELECT source, COUNT(*) FROM Dictionary GROUP BY source ORDER BY 2 DESC"
        ):
            print(f"   {src!r}: {cnt}")
finally:
    conn.close()
