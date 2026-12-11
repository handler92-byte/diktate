"""Identify the focused window.

Deliberately shallow: executable name and window title only, obtained from the window
handle. No UI Automation, and nothing here is ever transmitted to a speech provider - the
app name is used locally to pick an injection strategy and to skip the LLM pass in
code-shaped apps. (Wispr Flow scrapes the focused textbox's contents and streams it to
their server; we do not.)
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from dataclasses import dataclass

import win32api
import win32con
import win32gui
import win32process

from ..util import logging as log

_log = log.get("context")

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

# Every raw Win32 call below declares its argument and return types.
#
# This is not tidiness. ctypes assumes a 32-bit int return unless told otherwise, so an
# undeclared OpenProcess truncates the 64-bit HANDLE it returns. Passing that mangled
# value to CloseHandle can close an unrelated handle, and the process later dies with
# STATUS_HEAP_CORRUPTION (0xc0000374) far away from the actual mistake - which is exactly
# what was happening here, twice, while resolving the target window.
_k32 = ctypes.WinDLL("kernel32", use_last_error=True)
_u32 = ctypes.WinDLL("user32", use_last_error=True)

_k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_k32.OpenProcess.restype = wintypes.HANDLE
_k32.CloseHandle.argtypes = (wintypes.HANDLE,)
_k32.CloseHandle.restype = wintypes.BOOL
_k32.QueryFullProcessImageNameW.argtypes = (
    wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
)
_k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
_k32.GetCurrentThreadId.argtypes = ()
_k32.GetCurrentThreadId.restype = wintypes.DWORD

_u32.GetForegroundWindow.argtypes = ()
_u32.GetForegroundWindow.restype = wintypes.HWND
_u32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
_u32.GetWindowThreadProcessId.restype = wintypes.DWORD
_u32.IsIconic.argtypes = (wintypes.HWND,)
_u32.IsIconic.restype = wintypes.BOOL
_u32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_u32.ShowWindow.restype = wintypes.BOOL
_u32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
_u32.AttachThreadInput.restype = wintypes.BOOL
_u32.SetForegroundWindow.argtypes = (wintypes.HWND,)
_u32.SetForegroundWindow.restype = wintypes.BOOL
_u32.SetActiveWindow.argtypes = (wintypes.HWND,)
_u32.SetActiveWindow.restype = wintypes.HWND
_u32.SetFocus.argtypes = (wintypes.HWND,)
_u32.SetFocus.restype = wintypes.HWND


# Window classes belonging to the shell itself. None of these can hold text, so anything
# sent to them is simply discarded - which is how a 694-character dictation vanished into
# the desktop.
_SHELL_CLASSES = {
    "Progman",          # the desktop
    "WorkerW",          # the desktop's wallpaper layer
    "Shell_TrayWnd",    # the taskbar
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "Windows.UI.Core.CoreWindow",   # some shell surfaces, e.g. the Start menu
}


@dataclass(frozen=True)
class Target:
    exe: str
    title: str
    hwnd: int
    pid: int
    win_class: str = ""

    @property
    def is_unknown(self) -> bool:
        return not self.exe

    @property
    def accepts_text(self) -> bool:
        """False for shell surfaces that silently swallow whatever is sent to them."""
        return self.win_class not in _SHELL_CLASSES


UNKNOWN = Target(exe="", title="", hwnd=0, pid=0)


def _exe_for_pid(pid: int) -> str:
    if not pid:
        return ""
    handle = None
    try:
        handle = win32api.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        path = win32process.GetModuleFileNameEx(handle, 0)
        return path.rsplit("\\", 1)[-1].lower()
    except Exception:
        # Elevated or protected process: pywin32 refused, so ask Win32 directly.
        h = None
        try:
            h = _k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return ""
            buf = ctypes.create_unicode_buffer(512)
            size = wintypes.DWORD(512)      # in characters, not bytes
            if _k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return buf.value.rsplit("\\", 1)[-1].lower()
        except Exception:
            pass
        finally:
            # Closed exactly once, on every path. Closing a handle twice, or closing a
            # truncated one, corrupts the process handle table.
            if h:
                try:
                    _k32.CloseHandle(h)
                except Exception:
                    pass
        return ""
    finally:
        if handle is not None:
            try:
                win32api.CloseHandle(handle)
            except Exception:
                pass


def current() -> Target:
    try:
        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return UNKNOWN
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        title = win32gui.GetWindowText(hwnd) or ""
        try:
            win_class = win32gui.GetClassName(hwnd) or ""
        except Exception:
            win_class = ""
        return Target(
            exe=_exe_for_pid(pid), title=title, hwnd=hwnd, pid=pid, win_class=win_class
        )
    except Exception as exc:
        _log.debug("foreground lookup failed: %s", exc)
        return UNKNOWN


def focus_window(hwnd: int, timeout_ms: int = 900) -> bool:
    """Bring a window to the foreground and wait until it really is.

    Needed by the correction flow: the edit dialog takes keyboard focus, so after it
    closes we must put focus back on the window we originally typed into before sending
    any keystrokes. Windows restricts SetForegroundWindow to prevent apps stealing focus,
    so this attaches to the foreground thread's input queue first, which is the documented
    way for a window to hand focus back.
    """
    if not hwnd:
        return False
    try:
        hwnd = wintypes.HWND(hwnd)

        SW_RESTORE = 9
        if _u32.IsIconic(hwnd):
            _u32.ShowWindow(hwnd, SW_RESTORE)

        current = _u32.GetForegroundWindow()
        target_thread = _u32.GetWindowThreadProcessId(hwnd, None)
        current_thread = _u32.GetWindowThreadProcessId(current, None)
        this_thread = _k32.GetCurrentThreadId()

        attached = []
        for other in {current_thread, target_thread} - {this_thread, 0}:
            if _u32.AttachThreadInput(this_thread, other, True):
                attached.append(other)
        try:
            _u32.SetForegroundWindow(hwnd)
            _u32.SetActiveWindow(hwnd)
            _u32.SetFocus(hwnd)
        finally:
            for other in attached:
                _u32.AttachThreadInput(this_thread, other, False)

        deadline = time.perf_counter() + timeout_ms / 1000.0
        while time.perf_counter() < deadline:
            if _u32.GetForegroundWindow() == hwnd.value:
                time.sleep(0.05)      # let the app settle its caret
                return True
            time.sleep(0.02)
        _log.warning("could not restore focus to window %s", hwnd)
        return False
    except Exception as exc:
        _log.warning("focus restore failed: %s", exc)
        return False


def is_elevated_target(target: Target) -> bool:
    """Heuristic: we could not read the executable name of a live process.

    That normally means the target runs at a higher integrity level, in which case UIPI
    will silently drop our synthetic input.
    """
    return bool(target.pid) and not target.exe
