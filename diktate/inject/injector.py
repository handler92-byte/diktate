"""Put text into whatever window has focus.

Two strategies, chosen per call:

* **type**  - synthetic Unicode keystrokes. No clipboard side-effects, feels like typing,
  best for short text. Slower per character and can be coalesced by busy Electron renderers.
* **paste** - clipboard + Ctrl+V. Atomic and instant regardless of length, and far smoother
  in web contenteditables, but it borrows the clipboard and must give it back.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum

from . import clipboard, typer, win32
from ..context import foreground
from ..util import logging as log

_log = log.get("inject")


class Strategy(str, Enum):
    TYPE = "type"
    PASTE = "paste"


@dataclass
class InjectResult:
    ok: bool
    strategy: Strategy
    detail: str = ""
    elapsed_ms: int = 0
    # Exactly what was sent to the window, including any separating space the injector
    # added. The correction flow needs this to know how many characters to select.
    text: str = ""


@dataclass
class InjectorConfig:
    strategy: str = "hybrid"        # hybrid | type | paste
    space_between: str = "auto"     # auto | always | never
    continue_window_s: int = 600
    type_threshold: int = 25
    chunk_chars: int = 25
    chunk_delay_ms: int = 2
    paste_settle_ms: int = 60
    clipboard_retries: int = 10
    verify_clipboard: bool = True
    force_type: tuple[str, ...] = ()
    force_paste: tuple[str, ...] = ()


class Injector:
    def __init__(self, cfg: InjectorConfig | None = None):
        self.cfg = cfg or InjectorConfig()
        # Per-app success counters; apps that keep failing to paste get typed instead.
        self._paste_failures: dict[str, int] = {}
        # (when, app, last character) of the previous insertion, used to decide whether
        # this one is continuing the same sentence stream.
        self._last: tuple[float, str, str] | None = None

    def _needs_leading_space(self, text: str, target: foreground.Target) -> bool:
        """Should this insertion start with a space?

        Dictating twice in a row leaves the caret hard against the previous full stop, so
        the next utterance arrives as "...sentence.Next one". We cannot read the text
        field to check, so this infers it from the previous insertion: same app, recent
        enough, and the last thing we typed did not already end in whitespace.

        Biased towards adding the space, because a stray leading space is a cosmetic
        nuisance whereas a missing one is a visible error.
        """
        mode = self.cfg.space_between
        if mode == "never" or not text:
            return False
        if text[0].isspace():
            return False
        if mode == "always":
            return True

        if self._last is None:
            return False
        when, app, last_char = self._last
        if time.perf_counter() - when > self.cfg.continue_window_s:
            return False
        if app != target.exe:
            return False
        # A newline or space already separates them; anything else does not.
        return not last_char.isspace()

    # -- strategy selection -------------------------------------------------

    def choose(self, text: str, target: foreground.Target) -> Strategy:
        cfg = self.cfg
        if cfg.strategy == "type":
            return Strategy.TYPE
        if cfg.strategy == "paste":
            return Strategy.PASTE

        exe = target.exe
        if exe and exe in cfg.force_type:
            return Strategy.TYPE
        if exe and exe in cfg.force_paste:
            return Strategy.PASTE
        if exe and self._paste_failures.get(exe, 0) >= 3:
            return Strategy.TYPE
        if len(text) <= cfg.type_threshold:
            return Strategy.TYPE
        if clipboard.holds_unrestorable():
            # A copied file selection cannot be put back, so leave the clipboard alone.
            return Strategy.TYPE
        return Strategy.PASTE

    # -- public entry point -------------------------------------------------

    def inject(self, text: str, target: foreground.Target | None = None) -> InjectResult:
        if not text:
            return InjectResult(ok=True, strategy=Strategy.TYPE, detail="empty")

        target = target or foreground.current()
        started = time.perf_counter()

        if self._needs_leading_space(text, target):
            text = " " + text

        if foreground.is_elevated_target(target):
            _log.warning("target pid %s looks elevated; injection will likely fail", target.pid)

        strategy = self.choose(text, target)
        try:
            if strategy is Strategy.PASTE:
                res = self._paste(text)
                if not res.ok:
                    self._paste_failures[target.exe] = self._paste_failures.get(target.exe, 0) + 1
                    _log.info("paste failed (%s); falling back to typing", res.detail)
                    res = self._type(text)
            else:
                res = self._type(text)
        except win32.InjectionBlocked as exc:
            res = InjectResult(ok=False, strategy=strategy, detail=str(exc))
        except Exception as exc:
            _log.exception("injection error")
            res = InjectResult(ok=False, strategy=strategy, detail=repr(exc))

        if res.ok:
            self._last = (time.perf_counter(), target.exe, text[-1] if text else " ")

        res.text = text
        res.elapsed_ms = int((time.perf_counter() - started) * 1000)
        # The window title is logged too: "went to claude.exe" is not enough to tell a
        # successful insert from one that landed in a different window of the same app.
        _log.info(
            "inject strategy=%s ok=%s chars=%d app=%s [%s] class=%s %dms %s",
            res.strategy.value, res.ok, len(text), target.exe or "?",
            (target.title or "")[:48], target.win_class or "?", res.elapsed_ms, res.detail,
        )
        return res

    # -- strategies ---------------------------------------------------------

    def _type(self, text: str) -> InjectResult:
        win32.drain_modifiers()
        typer.type_text(text, self.cfg.chunk_chars, self.cfg.chunk_delay_ms)
        return InjectResult(ok=True, strategy=Strategy.TYPE)

    def _paste(self, text: str) -> InjectResult:
        try:
            saved = clipboard.save()
        except clipboard.ClipboardBusy as exc:
            return InjectResult(ok=False, strategy=Strategy.PASTE, detail=f"save: {exc}")

        try:
            try:
                clipboard.set_text(text)
            except clipboard.ClipboardBusy as exc:
                return InjectResult(ok=False, strategy=Strategy.PASTE, detail=f"set: {exc}")

            if self.cfg.verify_clipboard and not clipboard.verify_text(text):
                return InjectResult(
                    ok=False, strategy=Strategy.PASTE, detail="clipboard verify mismatch"
                )

            # Must happen after the clipboard write and immediately before Ctrl+V: the
            # user has just let go of Ctrl+Shift and a lingering Shift would turn this
            # into Ctrl+Shift+V (paste-as-plain-text in some apps).
            win32.drain_modifiers()
            win32.chord([win32.VK_CONTROL], win32.VK_V)
            time.sleep(self.cfg.paste_settle_ms / 1000.0)
            return InjectResult(ok=True, strategy=Strategy.PASTE)
        finally:
            clipboard.restore(saved)
