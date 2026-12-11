"""Compare the real and sandbox-virtualised copies of the history database."""

import os
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

# The real database, plus any copy an MSIX-packaged app's sandbox virtualised under
# %LOCALAPPDATA%\Packages\<package>\LocalCache\Roaming.
CANDIDATES = [Path(os.environ.get("APPDATA", "")) / "Diktate" / "diktate.db"]
_pkgs = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
if _pkgs.is_dir():
    CANDIDATES += sorted(_pkgs.glob("*/LocalCache/Roaming/Diktate/diktate.db"))

print(f"os.environ['APPDATA'] = {os.environ.get('APPDATA')}\n")

for path in CANDIDATES:
    print(f"--- {path}")
    if not path.exists():
        print("    missing\n")
        continue
    try:
        conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=3)
        n = conn.execute("SELECT COUNT(*) FROM dictation").fetchone()[0]
        print(f"    rows: {n}")
        if n:
            for r in conn.execute(
                "SELECT ts_utc, provider, latency_total_ms, asr_text, injected_text "
                "FROM dictation ORDER BY id DESC LIMIT 4"
            ):
                print(f"      {r[0]} {r[1]} {r[2]}ms")
                print(f"        asr     : {(r[3] or '')[:90]!r}")
                print(f"        injected: {(r[4] or '')[:90]!r}")
        conn.close()
    except Exception as exc:
        print(f"    error: {exc}")
    print()
