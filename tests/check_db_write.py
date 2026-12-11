"""Can a separate process write to the history database at all?"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.config import DB_PATH  # noqa: E402
from diktate.learn.store import Store  # noqa: E402

print(f"DB_PATH resolves to: {DB_PATH}")
print(f"before: {DB_PATH.stat().st_size} bytes, mtime {DB_PATH.stat().st_mtime}")

store = Store(DB_PATH)
rid = store.add_dictation(
    app_exe="selftest.exe", provider="selftest", asr_text="hello",
    injected_text="hello", latency_total_ms=123,
)
print(f"inserted row id={rid}")

last = store.last_dictation()
print(f"read back within process: {last.app_exe if last else None!r}")
store.close()

print(f"after:  {DB_PATH.stat().st_size} bytes, mtime {DB_PATH.stat().st_mtime}")

# Re-open cleanly to prove it persisted.
store2 = Store(DB_PATH)
again = store2.last_dictation()
print(f"read back in a fresh connection: {again.app_exe if again else None!r}")
rows = len(store2.recent(50))
print(f"total rows now: {rows}")
store2.close()
