"""Recover the text of a dictation that went into the wrong window.

Diktate stores every transcript locally, so a dictation delivered somewhere useless is
recoverable - the text is not lost, only misdelivered.

    python tests/recover.py            # the last few dictations
    python tests/recover.py explorer   # only those sent to a matching app
"""

import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.config import DB_PATH  # noqa: E402

app_filter = sys.argv[1].lower() if len(sys.argv) > 1 else None
limit = 6

conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
try:
    if app_filter:
        rows = conn.execute(
            "SELECT ts_utc, app_exe, LENGTH(injected_text), injected_text "
            "FROM dictation WHERE LOWER(app_exe) LIKE ? ORDER BY id DESC LIMIT ?",
            (f"%{app_filter}%", limit),
        ).fetchall()
    else:
        rows = conn.execute(
            "SELECT ts_utc, app_exe, LENGTH(injected_text), injected_text "
            "FROM dictation ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
finally:
    conn.close()

if not rows:
    print("nothing matching found")
    sys.exit(0)

for ts, app, n, text in rows:
    print("=" * 78)
    print(f"{ts}   ->  {app}   ({n} chars)")
    print("=" * 78)
    print(text or "")
    print()
