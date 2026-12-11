"""Events passed from the hotkey/audio threads to the controller."""

from __future__ import annotations

import time
from dataclasses import dataclass, field


@dataclass
class Event:
    t: float = field(default_factory=time.perf_counter)


@dataclass
class HotkeyDown(Event):
    """Push-to-talk combo became fully held."""


@dataclass
class HotkeyUp(Event):
    """A key of the combo was released."""


@dataclass
class DoubleTap(Event):
    """Combo tapped twice quickly - start or stop hands-free (latched) dictation."""


@dataclass
class Aborted(Event):
    """Another key joined the combo - this was an application shortcut, not dictation."""

    reason: str = "shortcut"


@dataclass
class CancelRequested(Event):
    """Esc pressed during a session."""


@dataclass
class FixRequested(Event):
    """Correction hotkey pressed - reopen the last dictation for editing."""


@dataclass
class Ignored(Event):
    """The hotkey listener declined to act on a key press; ``reason`` goes to the log."""

    reason: str = ""


@dataclass
class Shutdown(Event):
    pass
