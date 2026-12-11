"""Unicode keystroke synthesis via KEYEVENTF_UNICODE.

``wVk=0`` with ``KEYEVENTF_UNICODE`` makes Windows synthesise a VK_PACKET keystroke that
becomes a WM_CHAR carrying the exact code point. It is **layout-independent**, which is
precisely why it types Hebrew while the keyboard is on a US layout.

Note we deliberately do not use pynput's ``Controller`` for output: it calls ``VkKeyScan``
first and only falls back to the Unicode path when the character is absent from the active
layout. With a Hebrew layout active it would send layout-dependent virtual keys instead.
"""

from __future__ import annotations

import time

from . import win32
from ..util import logging as log

_log = log.get("inject.typer")

# One SendInput call per chunk of characters; each character is a down+up pair.
CHARS_PER_BATCH = 25


def _code_units(ch: str) -> list[int]:
    """UTF-16 code units for a character. Astral chars become a surrogate pair."""
    code = ord(ch)
    if code <= 0xFFFF:
        return [code]
    code -= 0x10000
    return [0xD800 + (code >> 10), 0xDC00 + (code & 0x3FF)]


# Whitespace is sent as real virtual keys rather than Unicode packets. A packet carries
# VK_PACKET as its virtual key, and some applications inspect the virtual key when deciding
# what to do with whitespace - which is how "Yes, run it now." can arrive as
# "Yes,runitnow." with every visible character intact and only the spaces missing.
_AS_VIRTUAL_KEY = {
    "\n": win32.VK_RETURN,
    "\r": win32.VK_RETURN,
    " ": win32.VK_SPACE,
    "\t": win32.VK_TAB,
}


def _char_events(ch: str) -> list[win32.INPUT]:
    vk = _AS_VIRTUAL_KEY.get(ch)
    if vk is not None:
        return [
            win32.key_event(vk=vk),
            win32.key_event(vk=vk, flags=win32.KEYEVENTF_KEYUP),
        ]
    events: list[win32.INPUT] = []
    for unit in _code_units(ch):
        events.append(win32.key_event(scan=unit, flags=win32.KEYEVENTF_UNICODE))
        events.append(
            win32.key_event(
                scan=unit, flags=win32.KEYEVENTF_UNICODE | win32.KEYEVENTF_KEYUP
            )
        )
    return events


def type_text(text: str, chunk_chars: int = CHARS_PER_BATCH, chunk_delay_ms: int = 2) -> None:
    """Type text as synthetic keystrokes. Raises InjectionBlocked under UIPI."""
    if not text:
        return
    # Normalise CRLF so we do not emit two Returns for one line break.
    text = text.replace("\r\n", "\n")

    for start in range(0, len(text), chunk_chars):
        chunk = text[start : start + chunk_chars]
        events: list[win32.INPUT] = []
        for ch in chunk:
            events.extend(_char_events(ch))
        win32.send(events)
        if chunk_delay_ms and start + chunk_chars < len(text):
            time.sleep(chunk_delay_ms / 1000.0)

    _log.debug("typed %d chars", len(text))


def select_left(count: int) -> None:
    """Extend the selection `count` characters to the left of the caret.

    Used instead of blind backspacing so the correction flow can copy what it is about to
    delete and check it first.
    """
    if count <= 0:
        return
    for start in range(0, count, CHARS_PER_BATCH):
        n = min(CHARS_PER_BATCH, count - start)
        events: list[win32.INPUT] = []
        for _ in range(n):
            events.append(win32.key_event(vk=win32.VK_LEFT, flags=win32.KEYEVENTF_EXTENDEDKEY))
            events.append(
                win32.key_event(
                    vk=win32.VK_LEFT,
                    flags=win32.KEYEVENTF_EXTENDEDKEY | win32.KEYEVENTF_KEYUP,
                )
            )
        # Hold Shift across the whole batch so every arrow extends one selection.
        batch = [win32.key_event(vk=win32.VK_SHIFT)]
        batch += events
        batch.append(win32.key_event(vk=win32.VK_SHIFT, flags=win32.KEYEVENTF_KEYUP))
        win32.send(batch)
        time.sleep(0.004)


def _arrow_batches(vk: int, count: int, mods: list[int]) -> None:
    """Press an arrow key `count` times with `mods` held across each batch."""
    for start in range(0, count, CHARS_PER_BATCH):
        n = min(CHARS_PER_BATCH, count - start)
        batch = [win32.key_event(vk=m) for m in mods]
        for _ in range(n):
            batch.append(win32.key_event(vk=vk, flags=win32.KEYEVENTF_EXTENDEDKEY))
            batch.append(
                win32.key_event(vk=vk, flags=win32.KEYEVENTF_EXTENDEDKEY | win32.KEYEVENTF_KEYUP)
            )
        batch += [win32.key_event(vk=m, flags=win32.KEYEVENTF_KEYUP) for m in reversed(mods)]
        win32.send(batch)
        time.sleep(0.004)


def select_words_left(count: int) -> None:
    """Extend the selection `count` word stops to the left (Ctrl+Shift+Left).

    A long dictation is a few hundred characters but only a hundred-odd words, so this
    gets most of the way there in a fraction of the keystrokes.
    """
    if count > 0:
        _arrow_batches(win32.VK_LEFT, count, [win32.VK_CONTROL, win32.VK_SHIFT])


def select_right(count: int) -> None:
    """Move the selection's left edge `count` characters right, shrinking it.

    The anchor stays where the caret started, so after selecting leftwards this undoes an
    overshoot without touching the right end.
    """
    if count > 0:
        _arrow_batches(win32.VK_RIGHT, count, [win32.VK_SHIFT])


def collapse_selection() -> None:
    """Drop a selection without altering the text, leaving the caret at its right edge."""
    win32.send([
        win32.key_event(vk=win32.VK_RIGHT, flags=win32.KEYEVENTF_EXTENDEDKEY),
        win32.key_event(vk=win32.VK_RIGHT,
                        flags=win32.KEYEVENTF_EXTENDEDKEY | win32.KEYEVENTF_KEYUP),
    ])


def press_backspace(count: int) -> None:
    """Delete `count` characters behind the caret, used by the correction flow."""
    if count <= 0:
        return
    for start in range(0, count, CHARS_PER_BATCH):
        n = min(CHARS_PER_BATCH, count - start)
        events: list[win32.INPUT] = []
        for _ in range(n):
            events.append(win32.key_event(vk=win32.VK_BACK))
            events.append(win32.key_event(vk=win32.VK_BACK, flags=win32.KEYEVENTF_KEYUP))
        win32.send(events)
        time.sleep(0.002)
