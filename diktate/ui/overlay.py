"""Small always-on-top recording indicator.

Two non-obvious requirements:

* **WS_EX_NOACTIVATE is mandatory.** Without it, showing the overlay pulls focus away from
  the textbox the user is dictating into, and the injection then goes nowhere. This is a
  genuinely confusing bug to diagnose, because the transcript is perfect and simply
  vanishes.
* The Tk root is created once and shown/hidden with deiconify/withdraw. Destroying and
  recreating toplevels leaks and eventually crashes.

Tk is not thread-safe, so every cross-thread update goes through ``root.after(0, ...)``.
"""

from __future__ import annotations

import ctypes
import queue
import tkinter as tk
from ctypes import wintypes

from ..util import logging as log

_log = log.get("ui.overlay")

GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TRANSPARENT = 0x00000020

COLORS = {
    "idle": ("#3a3a3a", "#9a9a9a"),
    "armed": ("#7a3b00", "#ffb057"),
    "listening": ("#7a0f1a", "#ff6b7a"),
    "finalizing": ("#5a4a00", "#ffd966"),
    "postprocess": ("#00445a", "#66d9ff"),
    "injecting": ("#0d4a24", "#6bdd9a"),
    "error": ("#5a0000", "#ff8080"),
}

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetParent.argtypes = (wintypes.HWND,)
_user32.GetParent.restype = wintypes.HWND
_user32.MonitorFromPoint.restype = wintypes.HANDLE
# Declared explicitly: an undeclared call truncates 64-bit values to int, which is how
# handle corruption creeps in. GetWindowLongPtrW is the 64-bit-correct form; the plain
# GetWindowLongW does not exist under that name in 64-bit user32.
_GetWindowLongPtr = getattr(_user32, "GetWindowLongPtrW", _user32.GetWindowLongW)
_SetWindowLongPtr = getattr(_user32, "SetWindowLongPtrW", _user32.SetWindowLongW)
_GetWindowLongPtr.argtypes = (wintypes.HWND, ctypes.c_int)
_GetWindowLongPtr.restype = ctypes.c_ssize_t
_SetWindowLongPtr.argtypes = (wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t)
_SetWindowLongPtr.restype = ctypes.c_ssize_t
_user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
_user32.GetCursorPos.restype = wintypes.BOOL


class Overlay:
    """Owns the Tk root. Must be constructed on the main thread."""

    def __init__(self, show_partials: bool = True, width: int = 320, height: int = 56):
        self.show_partials = show_partials
        self.width = width
        self.height = height

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.92)
        self.root.configure(bg="#1b1b1b")

        self.frame = tk.Frame(self.root, bg="#1b1b1b", padx=14, pady=8)
        self.frame.pack(fill="both", expand=True)

        self.dot = tk.Canvas(
            self.frame, width=14, height=14, bg="#1b1b1b", highlightthickness=0
        )
        self.dot.pack(side="left", padx=(0, 10))
        self._dot_id = self.dot.create_oval(2, 2, 12, 12, fill="#9a9a9a", outline="")

        self.label = tk.Label(
            self.frame,
            text="",
            bg="#1b1b1b",
            fg="#e8e8e8",
            font=("Segoe UI", 10),
            anchor="w",
            justify="left",
        )
        self.label.pack(side="left", fill="x", expand=True)

        self.meter = tk.Canvas(
            self.frame, width=60, height=14, bg="#1b1b1b", highlightthickness=0
        )
        self.meter.pack(side="right", padx=(10, 0))
        self._meter_id = self.meter.create_rectangle(0, 5, 0, 9, fill="#ff6b7a", outline="")

        self._applied_style = False
        self._visible = False

        # Every cross-thread update goes through this queue, drained by the main thread.
        #
        # Calling root.after() from a worker thread looks safe and mostly works, but Tcl
        # is not thread-safe and concurrent calls corrupt its heap. That is not
        # theoretical: with the level meter posting 20 updates a second from one thread
        # while the dictation thread changed state from another, the process died with
        # STATUS_HEAP_CORRUPTION (0xc0000374) in ntdll after about an hour of use - no
        # Python traceback, no shutdown, just gone.
        self._queue: queue.Queue = queue.Queue()
        self._quitting = False
        self.root.after(40, self._pump)

    # -- the only safe way in from another thread ---------------------------

    def submit(self, fn) -> None:
        """Queue a callable to run on the UI thread. Safe from anywhere."""
        try:
            self._queue.put_nowait(fn)
        except Exception:
            pass

    def _pump(self) -> None:
        if self._quitting:
            try:
                self.root.quit()
            except Exception:
                pass
            return
        drained = 0
        try:
            while drained < 64:          # bound the work per tick
                fn = self._queue.get_nowait()
                drained += 1
                try:
                    fn()
                except Exception:
                    _log.debug("overlay update failed", exc_info=True)
        except queue.Empty:
            pass
        self.root.after(40, self._pump)

    # -- window styling -----------------------------------------------------

    def _apply_exstyle(self) -> None:
        """Make the window non-activating, so it never steals focus."""
        if self._applied_style:
            return
        try:
            hwnd = wintypes.HWND(
                _user32.GetParent(wintypes.HWND(self.root.winfo_id()))
                or self.root.winfo_id()
            )
            current = _GetWindowLongPtr(hwnd, GWL_EXSTYLE)
            _SetWindowLongPtr(
                hwnd,
                GWL_EXSTYLE,
                current | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT,
            )
            self._applied_style = True
        except Exception as exc:
            _log.warning("could not set overlay window styles: %s", exc)

    def _position(self) -> None:
        """Bottom-centre of the monitor under the cursor, not the primary display."""
        try:
            self.root.update_idletasks()
            pt = wintypes.POINT()
            _user32.GetCursorPos(ctypes.byref(pt))
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            # Snap to the screen containing the cursor in a multi-monitor layout.
            origin_x = (pt.x // sw) * sw if sw else 0
            x = origin_x + (sw - self.width) // 2
            y = sh - self.height - 90
            self.root.geometry(f"{self.width}x{self.height}+{x}+{y}")
        except Exception:
            self.root.geometry(f"{self.width}x{self.height}+100+100")

    # -- public API (safe from any thread) ----------------------------------

    def set_state(self, phase: str, text: str = "") -> None:
        self.submit(lambda: self._set_state(phase, text))

    def set_level(self, level: float) -> None:
        self.submit(lambda: self._set_level(level))

    def hide(self) -> None:
        self.submit(self._hide)

    def destroy(self) -> None:
        # A plain flag rather than a queued call: shutdown can arrive from the tray
        # thread while the pump is mid-tick.
        self._quitting = True

    # -- main-thread implementations ----------------------------------------

    def _set_state(self, phase: str, text: str) -> None:
        if phase in ("idle", "hidden"):
            self._hide()
            return

        bg, fg = COLORS.get(phase, COLORS["idle"])
        self.dot.itemconfig(self._dot_id, fill=fg)

        caption = {
            "armed": "Listening…",
            "listening": "Listening…",
            "finalizing": "Transcribing…",
            "postprocess": "Polishing…",
            "injecting": "Inserting…",
            "error": "Error",
        }.get(phase, phase)

        if text and self.show_partials and phase in ("listening", "armed"):
            snippet = text[-46:]
            caption = f"…{snippet}" if len(text) > 46 else snippet
        elif text and phase in ("finalizing", "postprocess", "error"):
            # e.g. "No connection - transcribing offline, slower": the one case where
            # a dictation legitimately takes 10+ seconds, which looks like a freeze
            # unless the overlay says otherwise.
            caption = text[:60]

        self.label.config(text=caption, fg=fg if phase == "error" else "#e8e8e8")

        if not self._visible:
            self._position()
            self.root.deiconify()
            self._apply_exstyle()
            self.root.attributes("-topmost", True)
            self._visible = True

    def _set_level(self, level: float) -> None:
        if not self._visible:
            return
        width = max(0, min(60, int(level * 240)))
        self.meter.coords(self._meter_id, 0, 5, width, 9)

    def _hide(self) -> None:
        if self._visible:
            self.root.withdraw()
            self._visible = False
        self.meter.coords(self._meter_id, 0, 5, 0, 9)


class NullOverlay:
    """Stand-in when the overlay is disabled in config."""

    root = None

    def submit(self, fn) -> None: ...
    def set_state(self, phase: str, text: str = "") -> None: ...
    def set_level(self, level: float) -> None: ...
    def hide(self) -> None: ...
    def destroy(self) -> None: ...
