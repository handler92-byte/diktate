"""The correction key must work under a non-Latin keyboard layout.

Reported as "Ctrl+Shift+Z does nothing". With a Hebrew layout active the Z key reports the
character 'ז', so matching the configured 'z' failed and no correction event was ever
emitted. The earlier synthetic test passed because SendInput delivers a virtual key code
directly, bypassing layout translation entirely - it could never have caught this.
"""

import queue
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.hotkey import HotkeyListener  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


class FakeKey:
    """Mimics what pynput reports for a letter key under a given layout."""

    def __init__(self, char, vk):
        self.char = char
        self.vk = vk


listener = HotkeyListener(
    out=queue.Queue(), combo=["ctrl", "shift"], fix_combo=["ctrl", "shift", "z"]
)

check("configured character", listener.fix_char, "z")
check("resolved virtual key (VK_Z)", listener.fix_vk, 0x5A)

print("\n=== the same physical key across layouts ===")
# US layout: Z key reports 'z'.
check("US layout", listener._matches_fix(FakeKey("z", 0x5A)), True)
# Hebrew layout: the same physical key reports zayin - this is the reported failure.
check("Hebrew layout ('ז')", listener._matches_fix(FakeKey("ז", 0x5A)), True)
# With Ctrl held, Windows may report the control character instead.
check("control character (\x1a)", listener._matches_fix(FakeKey("\x1a", 0x5A)), True)
# Russian layout, for good measure.
check("Cyrillic layout ('я')", listener._matches_fix(FakeKey("я", 0x5A)), True)

print("\n=== other keys must not match ===")
check("T key", listener._matches_fix(FakeKey("t", 0x54)), False)
check("A key", listener._matches_fix(FakeKey("a", 0x41)), False)
# A key with no vk falls back to the character.
check("no vk, right char", listener._matches_fix(FakeKey("z", None)), True)
check("no vk, wrong char", listener._matches_fix(FakeKey("q", None)), False)

print("\n=== a Hebrew letter that is not the fix key ===")
# Physical S key under Hebrew reports 'ד'; must not trigger just because it is Hebrew.
check("Hebrew 'ד' on the S key", listener._matches_fix(FakeKey("ד", 0x53)), False)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("correction key is layout-independent")
