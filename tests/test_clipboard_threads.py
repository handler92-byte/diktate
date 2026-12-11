"""Concurrent clipboard access must not raise.

Reproduces the reported failure: error(1418, 'EmptyClipboard', 'Thread does not have a
clipboard open'). The Windows clipboard belongs to the thread that opened it, and several
threads here use it - the injector while pasting, the correction flow while verifying a
selection, and the fallback that hands text back when there is nowhere to type. Overlapping
operations left one running against a clipboard it never opened.
"""

import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.inject import clipboard  # noqa: E402

DURATION_S = 8.0
errors: list[str] = []
counts = {"set": 0, "get": 0, "save": 0, "restore": 0, "formats": 0}
stop = threading.Event()
lock = threading.Lock()


def bump(key):
    with lock:
        counts[key] += 1


def writer(tag: str):
    while not stop.is_set():
        try:
            clipboard.set_text(f"{tag}-{random.randint(1000, 9999)}")
            bump("set")
        except clipboard.ClipboardBusy:
            pass                       # a legitimate, handled outcome
        except Exception as exc:
            errors.append(f"set_text[{tag}]: {exc!r}")
        time.sleep(0.01)


def reader():
    while not stop.is_set():
        try:
            clipboard.get_text()
            bump("get")
        except clipboard.ClipboardBusy:
            pass
        except Exception as exc:
            errors.append(f"get_text: {exc!r}")
        time.sleep(0.008)


def saver_restorer():
    while not stop.is_set():
        try:
            saved = clipboard.save()
            bump("save")
            time.sleep(0.005)
            clipboard.restore(saved)
            bump("restore")
        except clipboard.ClipboardBusy:
            pass
        except Exception as exc:
            errors.append(f"save/restore: {exc!r}")
        time.sleep(0.01)


def inspector():
    while not stop.is_set():
        try:
            clipboard.holds_unrestorable()
            clipboard.holds_image()
            bump("formats")
        except clipboard.ClipboardBusy:
            pass
        except Exception as exc:
            errors.append(f"formats: {exc!r}")
        time.sleep(0.02)


clipboard.set_text("starting value")

threads = [
    threading.Thread(target=writer, args=("A",), daemon=True),
    threading.Thread(target=writer, args=("B",), daemon=True),
    threading.Thread(target=reader, daemon=True),
    threading.Thread(target=saver_restorer, daemon=True),
    threading.Thread(target=inspector, daemon=True),
]
print(f"hammering the clipboard from {len(threads)} threads for {DURATION_S:.0f}s...")
for t in threads:
    t.start()
time.sleep(DURATION_S)
stop.set()
time.sleep(0.4)

total = sum(counts.values())
print(f"  {counts}")
print(f"  {total} operations completed")

clipboard.set_text("")

print()
if errors:
    unique = sorted(set(errors))
    print(f"{len(errors)} error(s), {len(unique)} distinct:")
    for e in unique[:8]:
        print("  -", e)
    sys.exit(1)
if total < 200:
    print("too few operations to be meaningful")
    sys.exit(1)
print("concurrent clipboard access is safe")
