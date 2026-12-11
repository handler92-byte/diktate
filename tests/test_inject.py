"""Non-interactive checks for the injection layer.

Does NOT synthesise keystrokes - that would type into whatever window happens to be
focused. Keystroke behaviour is covered by tests/manual_inject.py, which is run by hand.
"""

import ctypes
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.context import foreground  # noqa: E402
from diktate.inject import clipboard, typer, win32  # noqa: E402
from diktate.inject.injector import Injector, InjectorConfig, Strategy  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


def check_true(label, got):
    check(label, bool(got), True)


# --- struct layout: a wrong ULONG_PTR here makes SendInput fail silently -------
expected = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
check("sizeof(INPUT)", ctypes.sizeof(win32.INPUT), expected)
check("sizeof(KEYBDINPUT)", ctypes.sizeof(win32.KEYBDINPUT), 24 if expected == 40 else 16)

# --- UTF-16 code unit splitting ----------------------------------------------
check("bmp latin", typer._code_units("A"), [0x41])
check("bmp hebrew alef", typer._code_units("א"), [0x5D0])
check("astral emoji is a surrogate pair", typer._code_units("😀"), [0xD83D, 0xDE00])

# Every Hebrew letter must be a single BMP unit (no surrogate handling needed).
heb_units = {len(typer._code_units(chr(c))) for c in range(0x05D0, 0x05EB)}
check("all hebrew letters are single units", heb_units, {1})

# --- event construction -------------------------------------------------------
ev = typer._char_events("א")
check("one hebrew char = down+up", len(ev), 2)
check("uses UNICODE flag", bool(ev[0].ki.dwFlags & win32.KEYEVENTF_UNICODE), True)
check("wVk is zero for unicode", ev[0].ki.wVk, 0)
check("wScan carries the codepoint", ev[0].ki.wScan, 0x5D0)
check("second event is keyup", bool(ev[1].ki.dwFlags & win32.KEYEVENTF_KEYUP), True)
check("tagged with DIKTATE_MARK", ev[0].ki.dwExtraInfo, win32.DIKTATE_MARK)

nl = typer._char_events("\n")
check("newline uses real VK_RETURN", nl[0].ki.wVk, win32.VK_RETURN)
check("newline is not a unicode packet", bool(nl[0].ki.dwFlags & win32.KEYEVENTF_UNICODE), False)

# --- foreground detection -----------------------------------------------------
tgt = foreground.current()
print(f"      foreground: exe={tgt.exe!r} pid={tgt.pid} title={tgt.title[:40]!r}")
check_true("foreground returns a pid", tgt.pid)

# --- clipboard round-trip: the failure mode that matters most ------------------
SENTINEL = "diktate-test-original-שלום-42"
clipboard.set_text(SENTINEL)
check("clipboard set/get", clipboard.get_text(), SENTINEL)
check("verify_text true", clipboard.verify_text(SENTINEL), True)
check("verify_text false", clipboard.verify_text("something else"), False)

saved = clipboard.save()
clipboard.set_text("TEMPORARY REPLACEMENT")
check("clipboard replaced", clipboard.get_text(), "TEMPORARY REPLACEMENT")
clipboard.restore(saved)
check("clipboard restored after replace", clipboard.get_text(), SENTINEL)

check("plain text does not block pasting", clipboard.holds_unrestorable(), False)
check("no image on a text-only clipboard", clipboard.holds_image(), False)

# --- strategy selection -------------------------------------------------------
inj = Injector(InjectorConfig(type_threshold=25))
check("short text types", inj.choose("hi there", tgt), Strategy.TYPE)
check("long text pastes", inj.choose("x" * 200, tgt), Strategy.PASTE)

forced = Injector(InjectorConfig(force_type=("chrome.exe",)))
chrome = foreground.Target(exe="chrome.exe", title="", hwnd=1, pid=1)
check("force_type honoured", forced.choose("x" * 200, chrome), Strategy.TYPE)

forced_p = Injector(InjectorConfig(force_paste=("gmail.exe",), type_threshold=25))
gmail = foreground.Target(exe="gmail.exe", title="", hwnd=1, pid=1)
check("force_paste honoured", forced_p.choose("hi", gmail), Strategy.PASTE)

adaptive = Injector(InjectorConfig())
adaptive._paste_failures["flaky.exe"] = 3
flaky = foreground.Target(exe="flaky.exe", title="", hwnd=1, pid=1)
check("repeat paste failures switch to typing", adaptive.choose("x" * 200, flaky), Strategy.TYPE)

# --- modifier probing ---------------------------------------------------------
check("stuck_modifiers returns a list", isinstance(win32.stuck_modifiers(), list), True)
check("drain_modifiers succeeds when idle", win32.drain_modifiers(200), True)

# leave the user's clipboard clean
clipboard.set_text("")

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all injection checks OK")
