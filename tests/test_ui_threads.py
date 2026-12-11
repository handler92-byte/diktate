"""Hammer the overlay from several threads at once.

Reproduces the conditions that killed the process: the level meter posting ~20 updates a
second from one thread while the dictation thread changed state from another, plus the
correction dialog opening from a third. Under the old code these all called root.after()
directly, and Tcl's heap eventually corrupted - STATUS_HEAP_CORRUPTION (0xc0000374) in
ntdll, no traceback, process gone.

A pass here means the process survived thousands of cross-thread updates.
"""

import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.ui.overlay import Overlay  # noqa: E402

DURATION_S = 12.0
PHASES = ["armed", "listening", "finalizing", "postprocess", "injecting", "error", "idle"]

overlay = Overlay(show_partials=True)
stop = threading.Event()
counts = {"level": 0, "state": 0, "hide": 0}
errors: list[str] = []


def meter_thread() -> None:
    """The 20 Hz level meter - the highest-frequency offender."""
    while not stop.is_set():
        try:
            overlay.set_level(random.random())
            counts["level"] += 1
        except Exception as exc:
            errors.append(f"set_level: {exc!r}")
        time.sleep(0.05)


def state_thread() -> None:
    """The dictation worker changing phase and streaming partial text."""
    while not stop.is_set():
        try:
            phase = random.choice(PHASES)
            overlay.set_state(phase, "partial text " * random.randint(1, 6))
            counts["state"] += 1
        except Exception as exc:
            errors.append(f"set_state: {exc!r}")
        time.sleep(0.02)


def hide_thread() -> None:
    """The controller returning to idle."""
    while not stop.is_set():
        try:
            overlay.hide()
            counts["hide"] += 1
        except Exception as exc:
            errors.append(f"hide: {exc!r}")
        time.sleep(0.11)


threads = [
    threading.Thread(target=meter_thread, daemon=True),
    threading.Thread(target=state_thread, daemon=True),
    threading.Thread(target=hide_thread, daemon=True),
    threading.Thread(target=state_thread, daemon=True),   # a second worker, as in real use
]
for t in threads:
    t.start()

print(f"hammering the overlay from {len(threads)} threads for {DURATION_S:.0f}s...")
deadline = time.time() + DURATION_S
try:
    while time.time() < deadline:
        overlay.root.update()      # stands in for mainloop, driving the pump
        time.sleep(0.01)
finally:
    stop.set()
    time.sleep(0.3)
    try:
        overlay.root.destroy()
    except Exception:
        pass

total = sum(counts.values())
print(f"  set_level {counts['level']}, set_state {counts['state']}, hide {counts['hide']}")
print(f"  {total} cross-thread updates survived")

if errors:
    print(f"\n{len(errors)} error(s) raised:")
    for e in errors[:8]:
        print("  -", e)
    sys.exit(1)
if total < 500:
    print("\nnot enough updates to be meaningful")
    sys.exit(1)
print("\noverlay survived concurrent updates")
