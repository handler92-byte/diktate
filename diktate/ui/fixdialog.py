"""The "fix that" dialog.

Wispr Flow learns corrections by scraping the focused textbox with UI Automation after each
paste and diffing it. This gets the same signal more cheaply and more accurately: the user
tells us directly what the text should have been, so the pair is a real correction rather
than an inference. (Their approach cannot distinguish "I fixed a misrecognition" from
"I changed my mind afterwards".)

Must be created on the main thread, like every other Tk window here.
"""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable

from ..util import logging as log

_log = log.get("ui.fix")


class FixDialog:
    def __init__(self, root: tk.Misc, submit_to_ui):
        """`submit_to_ui` queues work onto the Tk thread.

        The dialog is opened from the controller thread, and touching Tk from there -
        including via root.after - can corrupt Tcl's heap and kill the process outright.
        """
        self._root = root
        self._submit_to_ui = submit_to_ui
        self._win: tk.Toplevel | None = None
        self._entry: tk.Text | None = None
        self._on_submit: Callable[[str, bool], None] | None = None
        self._replace_var: tk.BooleanVar | None = None
        self._copy_button: tk.Button | None = None

    @property
    def is_open(self) -> bool:
        """Whether a correction is on screen. A plain attribute read, safe off the UI thread."""
        return self._win is not None

    def raise_(self) -> None:
        """Bring an open dialog back to the front, keeping whatever was typed into it."""
        self._submit_to_ui(self._raise)

    def _raise(self) -> None:
        if self._win is None:
            return
        try:
            self._win.deiconify()
            self._win.lift()
            self._win.focus_force()
            if self._entry is not None:
                self._entry.focus_set()
        except Exception:
            _log.debug("could not raise the correction dialog", exc_info=True)

    def show(
        self,
        original: str,
        on_submit: Callable[[str, bool], None],
        can_replace: bool = False,
        subtitle: str = "",
    ) -> None:
        """Open the editor. Safe to call from any thread."""
        self._submit_to_ui(lambda: self._show(original, on_submit, can_replace, subtitle))

    def _show(self, original: str, on_submit, can_replace: bool, subtitle: str) -> None:
        _log.info("correction dialog opening on the UI thread")
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass

        self._on_submit = on_submit
        win = tk.Toplevel(self._root)
        self._win = win
        win.title("Diktate - fix that dictation")
        win.attributes("-topmost", True)
        win.configure(bg="#1b1b1b")
        win.resizable(True, False)

        tk.Label(
            win,
            text="Correct the text below. Diktate will remember the fix.",
            bg="#1b1b1b", fg="#e8e8e8", font=("Segoe UI", 10), anchor="w",
        ).pack(fill="x", padx=14, pady=(12, 2))

        if subtitle:
            tk.Label(
                win, text=subtitle, bg="#1b1b1b", fg="#9a9a9a",
                font=("Segoe UI", 8), anchor="w",
            ).pack(fill="x", padx=14, pady=(0, 6))

        entry = tk.Text(
            win, height=4, width=68, wrap="word", bg="#262626", fg="#f0f0f0",
            insertbackground="#f0f0f0", font=("Segoe UI", 11),
            relief="flat", padx=8, pady=6,
        )
        entry.insert("1.0", original)
        entry.pack(fill="both", expand=True, padx=14, pady=4)
        entry.focus_force()
        self._entry = entry

        self._replace_var = tk.BooleanVar(value=can_replace)
        row = tk.Frame(win, bg="#1b1b1b")
        row.pack(fill="x", padx=14, pady=(4, 12))

        if can_replace:
            tk.Checkbutton(
                row, text="Also replace the text I just dictated",
                variable=self._replace_var, bg="#1b1b1b", fg="#c8c8c8",
                selectcolor="#262626", activebackground="#1b1b1b",
                activeforeground="#e8e8e8", font=("Segoe UI", 9), borderwidth=0,
                highlightthickness=0,
            ).pack(side="left")
        else:
            tk.Label(
                row, text="Saving copies the text to your clipboard — press Ctrl+V to paste.",
                bg="#1b1b1b", fg="#9a9a9a", font=("Segoe UI", 8),
            ).pack(side="left")

        tk.Button(
            row, text="Cancel", command=self._cancel, bg="#333", fg="#ddd",
            relief="flat", padx=12, font=("Segoe UI", 9),
        ).pack(side="right", padx=(8, 0))
        # An explicit button, because reaching for Ctrl+C here is a reasonable instinct
        # and it is worth not depending on keyboard bindings at all.
        self._copy_button = tk.Button(
            row, text="Copy", command=lambda: self._copy(None), bg="#333", fg="#ddd",
            relief="flat", padx=12, font=("Segoe UI", 9),
        )
        self._copy_button.pack(side="right", padx=(8, 0))
        tk.Button(
            row, text="Save  (Ctrl+Enter)", command=self._submit, bg="#2d6a4a", fg="#fff",
            relief="flat", padx=12, font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        win.bind("<Control-Return>", lambda _e: self._submit())
        win.bind("<Escape>", lambda _e: self._cancel())
        win.protocol("WM_DELETE_WINDOW", self._cancel)

        # Tk's text widget does not bind Ctrl+A to select-all - by default it moves the
        # caret to the start of the line. So pressing Ctrl+A then Ctrl+C selected nothing,
        # copied nothing, and left whatever was already on the clipboard in place, which
        # then pasted instead of the correction. Bind both explicitly.
        entry.bind("<Control-a>", self._select_all)
        entry.bind("<Control-A>", self._select_all)
        entry.bind("<Control-c>", self._copy)
        entry.bind("<Control-C>", self._copy)

        win.update_idletasks()
        x = (win.winfo_screenwidth() - win.winfo_width()) // 2
        y = (win.winfo_screenheight() - win.winfo_height()) // 3
        win.geometry(f"+{x}+{y}")

        # The parent root is withdrawn and borderless, so be explicit about surfacing
        # this window rather than trusting it to inherit sensible behaviour.
        win.deiconify()
        win.lift()
        win.focus_force()
        entry.focus_set()
        win.update()
        _log.info("correction dialog is on screen at %dx%d+%d+%d",
                  win.winfo_width(), win.winfo_height(), x, y)

    def _select_all(self, _event=None) -> str:
        if self._entry is None:
            return "break"
        self._entry.tag_add("sel", "1.0", "end-1c")
        self._entry.mark_set("insert", "1.0")
        self._entry.see("insert")
        return "break"      # stop Tk's default "move to line start" from also running

    def _copy(self, _event=None) -> str:
        """Copy the selection, or the whole box when nothing is selected.

        Copying nothing silently is the worst outcome here: the clipboard keeps its
        previous contents and the next paste inserts something unrelated.
        """
        if self._entry is None:
            return "break"
        try:
            text = self._entry.get("sel.first", "sel.last")
        except tk.TclError:
            text = self._entry.get("1.0", "end-1c")

        if not text:
            return "break"
        try:
            self._entry.clipboard_clear()
            self._entry.clipboard_append(text)
            self._entry.update()        # make the ownership stick before we return
            _log.info("copied %d chars from the correction dialog", len(text))
            if self._copy_button is not None:
                self._copy_button.config(text="Copied")
                self._entry.after(1200, lambda: self._reset_copy_label())
        except Exception:
            _log.exception("could not copy from the correction dialog")
        return "break"

    def _reset_copy_label(self) -> None:
        try:
            if self._copy_button is not None:
                self._copy_button.config(text="Copy")
        except Exception:
            pass

    def _submit(self) -> None:
        if self._entry is None or self._on_submit is None:
            return
        text = self._entry.get("1.0", "end-1c").strip()
        replace = bool(self._replace_var.get()) if self._replace_var else False
        self._close()
        try:
            self._on_submit(text, replace)
        except Exception:
            _log.exception("fix submit failed")

    def _cancel(self) -> None:
        _log.info("correction dialog cancelled")
        self._close()

    def _close(self) -> None:
        if self._win is not None:
            try:
                self._win.destroy()
            except Exception:
                pass
            self._win = None
            self._entry = None
