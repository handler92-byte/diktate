"""Raw Win32 input primitives.

The struct layout here is the part people get wrong on 64-bit: ``dwExtraInfo`` is a
``ULONG_PTR`` (8 bytes on x64), and getting it wrong makes ``SendInput`` return 0 with no
exception and nothing typed. The assertion at the bottom of this module fails loudly at
import rather than mysteriously at runtime.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
INPUT_HARDWARE = 2

KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004
KEYEVENTF_SCANCODE = 0x0008

VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_CONTROL = 0x11
VK_SHIFT = 0x10
VK_MENU = 0x12
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_TAB = 0x09
VK_V = 0x56
VK_Z = 0x5A
VK_BACK = 0x08
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_C = 0x43

MODIFIER_VKS = (
    VK_LSHIFT,
    VK_RSHIFT,
    VK_LCONTROL,
    VK_RCONTROL,
    VK_LMENU,
    VK_RMENU,
    VK_LWIN,
    VK_RWIN,
)

ERROR_ACCESS_DENIED = 5


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetForegroundWindow.restype = wintypes.HWND
user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
user32.GetWindowThreadProcessId.restype = wintypes.DWORD
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

# Tag for input we synthesised, so our own hook can tell it apart from the user's typing.
DIKTATE_MARK = 0x5713A400


class InjectionBlocked(RuntimeError):
    """SendInput was refused, almost always UIPI against an elevated window."""


def key_event(vk: int = 0, scan: int = 0, flags: int = 0) -> INPUT:
    return INPUT(
        type=INPUT_KEYBOARD,
        u=_INPUTUNION(
            ki=KEYBDINPUT(
                wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=DIKTATE_MARK
            )
        ),
    )


def send(events: list[INPUT]) -> int:
    """Send a batch atomically. Windows guarantees events in one call are not interleaved."""
    if not events:
        return 0
    arr = (INPUT * len(events))(*events)
    sent = user32.SendInput(len(events), arr, ctypes.sizeof(INPUT))
    if sent != len(events):
        err = ctypes.get_last_error()
        if err == ERROR_ACCESS_DENIED or sent == 0:
            raise InjectionBlocked(
                f"SendInput inserted {sent}/{len(events)} events (winerror {err}). "
                "The focused window is probably running elevated."
            )
    return sent


def tap(vk: int, flags: int = 0) -> None:
    send([key_event(vk=vk, flags=flags), key_event(vk=vk, flags=flags | KEYEVENTF_KEYUP)])


def chord(modifiers: list[int], vk: int) -> None:
    """Press modifiers, tap a key, release modifiers - as one atomic batch."""
    events = [key_event(vk=m) for m in modifiers]
    events.append(key_event(vk=vk))
    events.append(key_event(vk=vk, flags=KEYEVENTF_KEYUP))
    events.extend(key_event(vk=m, flags=KEYEVENTF_KEYUP) for m in reversed(modifiers))
    send(events)


def is_down(vk: int) -> bool:
    return bool(user32.GetAsyncKeyState(vk) & 0x8000)


def stuck_modifiers() -> list[int]:
    return [vk for vk in MODIFIER_VKS if is_down(vk)]


def drain_modifiers(timeout_ms: int = 400) -> bool:
    """Wait for physically-held modifiers to clear, then force them up.

    Mandatory before synthesising Ctrl+V. The user has just released the push-to-talk
    combo and key-ups can still be in flight; if Shift is logically down when the paste
    fires you get Ctrl+Shift+V, which is paste-as-plain-text in some apps and
    paste-and-match-style in others. With Ctrl+Shift as the hotkey this is not a corner
    case, it is the default path.

    Returns True if the modifiers cleared on their own.
    """
    deadline = time.perf_counter() + timeout_ms / 1000.0
    while time.perf_counter() < deadline:
        if not stuck_modifiers():
            return True
        time.sleep(0.005)

    still = stuck_modifiers()
    if still:
        send([key_event(vk=vk, flags=KEYEVENTF_KEYUP) for vk in still])
        time.sleep(0.01)
    return False


def foreground_pid() -> int:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return 0
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def clipboard_sequence() -> int:
    return int(user32.GetClipboardSequenceNumber())


_EXPECTED = 40 if ctypes.sizeof(ctypes.c_void_p) == 8 else 28
assert ctypes.sizeof(INPUT) == _EXPECTED, (
    f"INPUT struct is {ctypes.sizeof(INPUT)} bytes, expected {_EXPECTED}. "
    "SendInput will silently fail with a wrong layout."
)
