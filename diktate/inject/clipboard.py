"""Clipboard save / set / verify / restore.

Losing the user's clipboard is this app's worst possible failure mode, so every path that
replaces clipboard contents restores them in a ``finally`` block.

Scope note: only text formats are round-tripped. Restoring arbitrary formats faithfully is
not realistically achievable - apps use delayed rendering (SetClipboardData with NULL, data
produced on demand), and re-setting those converts a lazy handle into eager bytes, breaking
paste-special links. When the clipboard holds a non-text format we do not touch it at all;
the injector types instead.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager

import win32clipboard as wc
import win32con

from ..util import logging as log

_log = log.get("inject.clipboard")

CF_HTML: int | None = None
_TEXT_FORMATS: tuple[int, ...] = ()


def _init_formats() -> None:
    global CF_HTML, _TEXT_FORMATS
    if _TEXT_FORMATS:
        return
    try:
        CF_HTML = wc.RegisterClipboardFormat("HTML Format")
    except Exception:  # pragma: no cover - registration effectively never fails
        CF_HTML = None
    _TEXT_FORMATS = tuple(
        f for f in (win32con.CF_UNICODETEXT, win32con.CF_TEXT, CF_HTML) if f
    )


class ClipboardBusy(RuntimeError):
    """OpenClipboard kept failing - another process is holding it."""


# The Windows clipboard is owned by whichever *thread* opened it, and several threads here
# touch it: the injector while pasting, the correction flow while verifying a selection,
# and the fallback that hands text back when there is nowhere to type. Interleaving those
# leaves an operation running against a clipboard it never opened, which surfaces as
# error 1418, ERROR_CLIPBOARD_NOT_OPEN ("thread does not have a clipboard open").
#
# This lock serialises every access, and the context manager guarantees the open and close
# are balanced even when the body raises.
_LOCK = threading.RLock()

ERROR_CLIPBOARD_NOT_OPEN = 1418


def _open(retries: int = 10, delay_s: float = 0.02) -> None:
    """OpenClipboard with retry.

    A single attempt fails regularly: Chrome, Teams, and every clipboard manager open the
    clipboard reactively on each change, which is exactly when we want it.
    """
    last: Exception | None = None
    for _ in range(retries):
        try:
            wc.OpenClipboard()
            return
        except Exception as exc:
            last = exc
            time.sleep(delay_s)
    raise ClipboardBusy(f"could not open clipboard after {retries} attempts: {last}")


def _close() -> None:
    try:
        wc.CloseClipboard()
    except Exception:
        pass


@contextmanager
def _clipboard(retries: int = 10):
    """Hold the clipboard open for the duration of a block, exclusively."""
    with _LOCK:
        _open(retries)
        try:
            yield
        finally:
            _close()


def available_formats() -> list[int]:
    _init_formats()
    with _clipboard():
        fmts, f = [], 0
        while True:
            f = wc.EnumClipboardFormats(f)
            if not f:
                break
            fmts.append(f)
        return fmts


# Binary clipboard formats are NOT round-tripped, deliberately.
#
# Saving an image and putting it back after a paste looked like a clean win - it let long
# transcripts keep using the reliable paste path while a screenshot sat on the clipboard.
# It also caused three process-killing heap corruptions (0xc0000374), which faulthandler
# eventually pinned to SetClipboardData inside restore(). EmptyClipboard frees the memory
# belonging to the previous clipboard owner, so handing that buffer back afterwards is at
# best fragile and at worst a use-after-free.
#
# The safe behaviour is the original one: when the clipboard holds anything we cannot
# faithfully reproduce, leave it alone entirely and type the text instead. Typing is a
# little slower but it is correct, and it no longer drops spaces now that whitespace is
# sent as a real virtual key.
_UNRESTORABLE_FORMATS = (
    win32con.CF_BITMAP,
    win32con.CF_DIB,
    win32con.CF_DIBV5,
    win32con.CF_HDROP,
)


def holds_unrestorable() -> bool:
    """True if the clipboard holds something a save/restore cycle would destroy."""
    _init_formats()
    try:
        fmts = set(available_formats())
    except ClipboardBusy:
        return True  # cannot inspect it, so do not risk clobbering it
    if not fmts:
        return False
    return bool(fmts & set(_UNRESTORABLE_FORMATS))


def holds_image() -> bool:
    _init_formats()
    try:
        return bool(
            set(available_formats()) & {win32con.CF_DIB, win32con.CF_DIBV5, win32con.CF_BITMAP}
        )
    except ClipboardBusy:
        return False


def save() -> dict[int, object]:
    """Snapshot the text formats on the clipboard.

    Text only, on purpose - see the note on _UNRESTORABLE_FORMATS above. Anything binary
    is never captured here, because putting it back is what corrupted the heap. When such
    a format is present the injector types instead and the clipboard is never touched.
    """
    _init_formats()
    saved: dict[int, object] = {}
    with _clipboard():
        for fmt in _TEXT_FORMATS:
            try:
                if wc.IsClipboardFormatAvailable(fmt):
                    data = wc.GetClipboardData(fmt)
                    # Own the bytes rather than whatever buffer pywin32 handed back; the
                    # source is freed by the EmptyClipboard that follows.
                    if isinstance(data, (bytes, bytearray, memoryview)):
                        data = bytes(data)
                    saved[fmt] = data
            except Exception as exc:
                _log.debug("could not read clipboard format %s: %s", fmt, exc)
    return saved


def set_text(text: str) -> None:
    _init_formats()
    # Retried as a whole. If the clipboard is snatched between opening and writing, the
    # write fails with ERROR_CLIPBOARD_NOT_OPEN and the only safe recovery is to start the
    # sequence again rather than press on against a clipboard we no longer hold.
    last: Exception | None = None
    for attempt in range(3):
        try:
            with _clipboard():
                wc.EmptyClipboard()
                wc.SetClipboardData(win32con.CF_UNICODETEXT, text)
            return
        except ClipboardBusy:
            raise
        except Exception as exc:
            last = exc
            if getattr(exc, "winerror", None) != ERROR_CLIPBOARD_NOT_OPEN and attempt == 0:
                _log.debug("clipboard write failed: %s", exc)
            time.sleep(0.05 * (attempt + 1))
    raise ClipboardBusy(f"could not write to the clipboard: {last}")


def get_text() -> str | None:
    with _clipboard():
        if wc.IsClipboardFormatAvailable(win32con.CF_UNICODETEXT):
            return wc.GetClipboardData(win32con.CF_UNICODETEXT)
        return None


def verify_text(expected: str) -> bool:
    """Confirm our write actually landed.

    Not paranoia: if another process wrote between our set and the paste, we would inject
    their content into the user's document.
    """
    try:
        return get_text() == expected
    except ClipboardBusy:
        return False


def restore(saved: dict[int, object]) -> None:
    """Put back what save() captured. Never raises - losing the user's clipboard is bad,
    but raising here would also abort whatever cleanup called us."""
    _init_formats()
    if not saved:
        return
    for attempt in range(3):
        try:
            with _clipboard():
                wc.EmptyClipboard()
                for fmt, data in saved.items():
                    if data is None:
                        continue
                    try:
                        wc.SetClipboardData(fmt, data)
                    except Exception as exc:
                        _log.debug("could not restore clipboard format %s: %s", fmt, exc)
            return
        except Exception as exc:
            if attempt == 2:
                _log.warning("could not restore the clipboard: %s", exc)
            else:
                time.sleep(0.05 * (attempt + 1))
