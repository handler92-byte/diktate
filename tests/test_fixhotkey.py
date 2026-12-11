"""Does Ctrl+Shift+Z actually produce a FixRequested event?

Synthesises the real key sequence through SendInput and watches what the listener emits,
rather than reasoning about what pynput reports for a letter pressed with Ctrl held.
"""

import queue
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import events  # noqa: E402
from diktate.hotkey import HotkeyListener  # noqa: E402
from diktate.inject import win32  # noqa: E402

VK_Z = 0x5A
VK_T = 0x54

out: queue.Queue = queue.Queue()
# The keys here come from SendInput, which the listener ignores by default - synthetic
# input is not the user asking for anything - so this test opts back in.
listener = HotkeyListener(
    out=out, combo=["ctrl", "shift"], fix_combo=["ctrl", "shift", "z"],
    ignore_synthetic=False,
)
listener.start()
time.sleep(0.7)


def drain(wait=0.6):
    time.sleep(wait)
    got = []
    while True:
        try:
            got.append(type(out.get_nowait()).__name__)
        except queue.Empty:
            return got


def press_combo_with(vk: int | None, hold=0.4):
    """Hold Ctrl+Shift, optionally tap a letter, then release."""
    win32.send([win32.key_event(vk=win32.VK_CONTROL), win32.key_event(vk=win32.VK_SHIFT)])
    time.sleep(0.12)
    if vk is not None:
        win32.send([
            win32.key_event(vk=vk),
            win32.key_event(vk=vk, flags=win32.KEYEVENTF_KEYUP),
        ])
    time.sleep(hold)
    win32.send([
        win32.key_event(vk=win32.VK_SHIFT, flags=win32.KEYEVENTF_KEYUP),
        win32.key_event(vk=win32.VK_CONTROL, flags=win32.KEYEVENTF_KEYUP),
    ])


failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


try:
    drain(0.3)

    print("=== Ctrl+Shift held alone -> dictation ===")
    press_combo_with(None)
    seq = drain()
    check("starts and ends a dictation", seq, ["HotkeyDown", "HotkeyUp"])

    print("\n=== Ctrl+Shift+Z -> correction ===")
    press_combo_with(VK_Z)
    seq = drain()
    print(f"      events: {seq}")
    check("emits FixRequested", "FixRequested" in seq, True)
    check("also aborts the accidental dictation", "Aborted" in seq, True)

    print("\n=== Ctrl+Shift+T -> neither (an ordinary app shortcut) ===")
    press_combo_with(VK_T)
    seq = drain()
    print(f"      events: {seq}")
    check("no FixRequested", "FixRequested" in seq, False)
    check("dictation aborted", "Aborted" in seq, True)
finally:
    listener.stop()
    win32.drain_modifiers()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("fix hotkey OK")
