"""System tray icon and menu.

Runs pystray on a background thread. That is safe on Windows (the main-thread requirement
in pystray's docs is driven by macOS and X11), and it leaves the main thread free for
tkinter, which genuinely cannot run anywhere else.
"""

from __future__ import annotations

import threading
from collections.abc import Callable

import pystray
from PIL import Image, ImageDraw

from ..util import logging as log

_log = log.get("ui.tray")

_DOT_COLORS = {
    "idle": (140, 140, 145),
    "armed": (255, 176, 87),
    "listening": (255, 90, 105),
    "finalizing": (255, 214, 102),
    "postprocess": (102, 217, 255),
    "injecting": (107, 221, 154),
    "error": (255, 96, 96),
    "disabled": (90, 90, 90),
}


def _make_icon(color: tuple[int, int, int], hollow: bool = False) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    if hollow:
        draw.ellipse((8, 8, 56, 56), outline=color + (255,), width=6)
    else:
        draw.ellipse((8, 8, 56, 56), fill=color + (255,))
        draw.ellipse((22, 18, 42, 38), fill=(24, 24, 24, 255))
        draw.rectangle((30, 36, 34, 46), fill=(24, 24, 24, 255))
    return img


class Tray:
    def __init__(
        self,
        on_quit: Callable[[], None],
        on_toggle_enabled: Callable[[], bool],
        on_pin_engine: Callable[[str | None], None],
        engine_names: list[str],
        on_open: Callable[[str], None],
        status_text: Callable[[], str],
        is_enabled: Callable[[], bool],
        current_engine: Callable[[], str | None],
    ):
        self._on_quit = on_quit
        self._on_toggle_enabled = on_toggle_enabled
        self._on_pin_engine = on_pin_engine
        self._on_open = on_open
        self._status_text = status_text
        self._is_enabled = is_enabled
        self._current_engine = current_engine
        self.engine_names = engine_names

        self._icons = {name: _make_icon(c) for name, c in _DOT_COLORS.items()}
        self._icons["disabled"] = _make_icon(_DOT_COLORS["disabled"], hollow=True)

        self.icon = pystray.Icon(
            "diktate", self._icons["idle"], "Diktate - idle", menu=self._build_menu()
        )
        self._thread: threading.Thread | None = None

    # -- menu ---------------------------------------------------------------

    def _engine_items(self) -> list[pystray.MenuItem]:
        def make(name: str | None, label: str):
            return pystray.MenuItem(
                label,
                lambda _i, _it: self._on_pin_engine(name),
                checked=lambda _it, n=name: self._current_engine() == n,
                radio=True,
            )

        items = [make(None, "Auto")]
        items += [make(n, n) for n in self.engine_names]
        return items

    def _build_menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem(lambda _i: self._status_text(), None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(
                "Dictation enabled",
                lambda _i, _it: self._on_toggle_enabled(),
                checked=lambda _it: self._is_enabled(),
            ),
            pystray.MenuItem("Engine", pystray.Menu(*self._engine_items())),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Edit vocabulary…", lambda _i, _it: self._on_open("glossary")),
            pystray.MenuItem("Edit settings…", lambda _i, _it: self._on_open("config")),
            pystray.MenuItem("Open log folder", lambda _i, _it: self._on_open("logs")),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _i, _it: self._quit()),
        )

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self.icon.run, name="tray", daemon=True)
        self._thread.start()

    def _quit(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
        self._on_quit()

    def stop(self) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass

    # -- updates (safe from any thread) -------------------------------------

    def set_phase(self, phase: str, detail: str = "") -> None:
        key = phase if self._is_enabled() else "disabled"
        try:
            self.icon.icon = self._icons.get(key, self._icons["idle"])
            title = f"Diktate - {phase}"
            if detail:
                title += f": {detail[:60]}"
            self.icon.title = title[:127]
        except Exception as exc:
            _log.debug("tray update failed: %s", exc)

    def refresh(self) -> None:
        try:
            self.icon.update_menu()
        except Exception:
            pass
