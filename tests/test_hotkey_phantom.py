"""Key presses the user did not make must not start or stop a dictation.

Found 24.11.2026: hands-free dictations were being stopped mid-sentence, 47-54 seconds in,
with nobody touching the keyboard. The log proved the stop arrived as a Ctrl+Shift press
through the keyboard hook, and nothing inside Diktate sends one. Two ways that can happen
without the user:

* another program synthesises the keys (Windows flags such input as injected);
* the listener's own record of held keys is stale - a release it never saw - so one real
  key completes a combo that is not actually held.

The listener now refuses both, and remembers the last few key edges so the log can say
what ended a session.
"""

import queue
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from pynput import keyboard  # noqa: E402

from diktate.hotkey import HotkeyListener  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


CTRL, SHIFT = keyboard.Key.ctrl_l, keyboard.Key.shift
Z = keyboard.KeyCode(vk=0x5A, char="z")


def make(held=(), **kw):
    """A listener whose view of the OS key state is the set ``held`` (mutable)."""
    out: queue.Queue = queue.Queue()
    hk = HotkeyListener(out=out, combo=["ctrl", "shift"], fix_combo=["ctrl", "shift", "z"], **kw)
    hk._listener = keyboard.Listener()      # never started: used only for canonical()
    os_state = set(held)
    hk._os_held = lambda key: key in os_state
    return hk, out, os_state


def drain(out):
    got = []
    while not out.empty():
        ev = out.get_nowait()
        got.append(type(ev).__name__ + (f"({ev.reason})" if getattr(ev, "reason", "") else ""))
    return got


def tap(hk, os_state, synthetic=False):
    """Press and release Ctrl+Shift the way the hook would report it."""
    for key in (CTRL, SHIFT):
        os_state.add(hk._canonical(key))
        hk._on_press(key, synthetic)
    for key in (SHIFT, CTRL):
        os_state.discard(hk._canonical(key))
        hk._on_release(key, synthetic)


print("=== a real double tap still starts hands-free, and a real tap still stops it ===")
hk, out, os_state = make()
tap(hk, os_state)
time.sleep(0.02)
tap(hk, os_state)
check("double tap", drain(out), ["HotkeyDown", "HotkeyUp", "DoubleTap", "HotkeyUp"])
hk._last_release = 0.0                      # ...the user talks for a while...
tap(hk, os_state)
check("a later real tap", drain(out), ["HotkeyDown", "HotkeyUp"])

print("\n=== synthetic Ctrl+Shift does nothing ===")
hk, out, os_state = make()
tap(hk, os_state, synthetic=True)
check("no dictation, and the log is told once", drain(out), ["Ignored(synthetic key press)"])
check("nothing is remembered as held", hk._down, set())
tap(hk, os_state)
check("the real keys work straight afterwards", drain(out), ["HotkeyDown", "HotkeyUp"])

print("\n=== a synthetic key cannot complete a combo the user half-holds ===")
hk, out, os_state = make()
os_state.add(hk._canonical(CTRL))
hk._on_press(CTRL)                          # the user really holds Ctrl (Ctrl+C, say)
hk._on_press(SHIFT, True)                   # something else injects Shift
check("no dictation", [e for e in drain(out) if not e.startswith("Ignored")], [])

print("\n=== synthetic letters do not abort a real hold ===")
hk, out, os_state = make()
for key in (CTRL, SHIFT):
    os_state.add(hk._canonical(key))
    hk._on_press(key)
hk._on_press(Z, True)
check("the hold goes on", drain(out), ["HotkeyDown"])

print("\n=== opting out, for combo keys that come from a remapping tool ===")
hk, out, os_state = make(ignore_synthetic=False)
tap(hk, os_state, synthetic=True)
check("synthetic keys count", drain(out), ["HotkeyDown", "HotkeyUp"])

print("\n=== a stale Ctrl plus a lone Shift is not the combo ===")
hk, out, os_state = make()
hk._down.add(hk._canonical(CTRL))           # a release the hook never delivered
os_state.add(hk._canonical(SHIFT))
hk._on_press(SHIFT)                         # typing a capital letter
check("no dictation", drain(out), ["Ignored(ctrl was not actually held)"])
check("the stale key is forgotten", hk._canonical(CTRL) in hk._down, False)
hk._on_release(SHIFT)
os_state.clear()
tap(hk, os_state)
check("and the real combo works", drain(out), ["HotkeyDown", "HotkeyUp"])

print("\n=== stale modifiers do not turn a capital Z into a correction ===")
hk, out, os_state = make()
hk._down |= {hk._canonical(CTRL), hk._canonical(SHIFT)}
hk._aborted = True                          # as after any shortcut
hk._on_press(Z)
check("no correction dialog", "FixRequested" in drain(out), False)

print("\n=== the trace explains a stop without recording what was typed ===")
hk, out, os_state = make()
hk._on_press(keyboard.KeyCode(vk=0x50, char="p"))
hk._on_release(keyboard.KeyCode(vk=0x50, char="p"))
tap(hk, os_state, synthetic=True)
text = hk.trace_text()
print("      " + text)
check("letters are anonymous", " p " in text or "'p'" in text, False)
check("modifiers are named", "ctrl down" in text and "shift up" in text, True)
check("synthetic input is marked", "(synthetic)" in text, True)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("phantom key handling OK")
