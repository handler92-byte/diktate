"""A key the listener wrongly believes is held must not disable the hotkeys.

Found on the second machine (18.11.2026): Ctrl+Shift+Z went dead until Diktate was
restarted. Three faults, each enough on its own:

* A release that arrived while the listener was muted (Diktate typing its own text) was
  ignored outright, so a key that slipped into ``_down`` around the mute stayed there, and
  every later press of it was discarded as auto-repeat.
* Nothing ever aged such a key out.
* The correction key was matched on the *canonical* key, which pynput builds from the
  character alone - the virtual key code is gone, so the layout-proof comparison never
  ran and the Z key under a Hebrew layout ('ז') did not match. The older layout test
  called ``_matches_fix`` directly and so never saw this.

These tests drive ``_on_press`` / ``_on_release`` with real pynput key objects and
pynput's own canonicalisation, i.e. the path a physical keystroke takes.
"""

import queue
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from pynput import keyboard  # noqa: E402

from diktate import events, hotkey  # noqa: E402
from diktate.hotkey import HotkeyListener  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


def make():
    out: queue.Queue = queue.Queue()
    hk = HotkeyListener(out=out, combo=["ctrl", "shift"], fix_combo=["ctrl", "shift", "z"])
    hk._listener = keyboard.Listener()      # never started: used only for canonical()
    hk._os_held = lambda key: True          # no real keys are pressed in these tests
    return hk, out


def drain(out):
    names = []
    while not out.empty():
        names.append(type(out.get_nowait()).__name__)
    return names


CTRL, SHIFT = keyboard.Key.ctrl_l, keyboard.Key.shift
VK_Z = 0x5A


def z_key(char):
    return keyboard.KeyCode(vk=VK_Z, char=char)


print("=== the correction key, through the real press path ===")
for label, char in (("US layout 'z'", "z"), ("Hebrew layout 'ז'", "ז"), ("control character", "\x1a")):
    hk, out = make()
    hk._on_press(CTRL)
    hk._on_press(SHIFT)
    hk._on_press(z_key(char))
    check(f"{label} requests a correction", "FixRequested" in drain(out), True)

hk, out = make()
hk._on_press(CTRL)
hk._on_press(SHIFT)
hk._on_press(keyboard.KeyCode(vk=0x54, char="t"))
check("another letter does not", "FixRequested" in drain(out), False)

print("\n=== a release during our own typing is still a release ===")
hk, out = make()
z = hk._canonical(z_key("z"))
hk.mute(True)
hk._down.add(z)                         # slipped in as the mute began (hook thread vs worker)
hk._on_release(z_key("z"))
check("the key is forgotten", z in hk._down, False)
check("and nothing is emitted while muted", drain(out), [])
hk.mute(False)
hk._on_press(CTRL)
hk._on_press(SHIFT)
hk._on_press(z_key("z"))
check("so the next correction works", "FixRequested" in drain(out), True)

print("\n=== unmuting starts from a clean slate ===")
hk, out = make()
hk.mute(True)
hk._down.add(hk._canonical(SHIFT))
hk.mute(False)
check("nothing carried over from the injection", hk._down, set())
hk._on_press(CTRL)
check("a lone Ctrl does not start a dictation", drain(out), [])

print("\n=== a key whose release was never seen ages out ===")
hk, out = make()
hk._down.add(z)                         # e.g. released while an admin window had focus
hk._pressed_at[z] = time.monotonic() - 30.0
hk._on_press(CTRL)
hk._on_press(SHIFT)
hk._on_press(z_key("z"))
check("a press after a long silence is a real press", "FixRequested" in drain(out), True)

print("\n=== real auto-repeat is still ignored ===")
hk, out = make()
hk._on_press(CTRL)
for _ in range(5):
    hk._on_press(SHIFT)                 # held: Windows repeats the last key pressed
check("one hold, one event", drain(out), ["HotkeyDown"])
hk._on_release(SHIFT)
check("and one release", drain(out), ["HotkeyUp"])
check("the gap is longer than the slowest repeat delay", hotkey._REPEAT_GAP_S > 1.0, True)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("hotkey stuck-key handling OK")
