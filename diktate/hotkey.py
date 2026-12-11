"""Global push-to-talk hotkey.

Everything in the pynput callbacks is a set operation plus a queue put. This is not a style
preference: pynput installs a WH_KEYBOARD_LL hook, and Windows enforces
``LowLevelHooksTimeout`` (300 ms by default). Exceed it and Windows silently unhooks the
callback - the hotkey then stops working forever with no error and no exception. That is
the classic "worked for an hour then died" failure, and the only defence is to do no real
work here.

The other subtlety is shortcut coexistence. The combo is Ctrl+Shift, which is also the
prefix of a great many application shortcuts. If any non-modifier key joins the combo we
abort the session immediately, so Ctrl+Shift+T still reopens a browser tab instead of
dictating into it.
"""

from __future__ import annotations

import collections
import queue
import time

from pynput import keyboard

from . import events
from .util import logging as log

_log = log.get("hotkey")

_ALIASES: dict[str, object] = {
    "ctrl": keyboard.Key.ctrl,
    "control": keyboard.Key.ctrl,
    "shift": keyboard.Key.shift,
    "alt": keyboard.Key.alt,
    "cmd": keyboard.Key.cmd,
    "win": keyboard.Key.cmd,
    "super": keyboard.Key.cmd,
}

_SIDED = {
    "left": {
        keyboard.Key.ctrl: keyboard.Key.ctrl_l,
        keyboard.Key.shift: keyboard.Key.shift_l,
        keyboard.Key.alt: keyboard.Key.alt_l,
        keyboard.Key.cmd: keyboard.Key.cmd_l,
    },
    "right": {
        keyboard.Key.ctrl: keyboard.Key.ctrl_r,
        keyboard.Key.shift: keyboard.Key.shift_r,
        keyboard.Key.alt: keyboard.Key.alt_r,
        keyboard.Key.cmd: keyboard.Key.cmd_r,
    },
}

_MODIFIERS = {
    keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r,
    keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r,
    keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r, keyboard.Key.alt_gr,
    keyboard.Key.cmd, keyboard.Key.cmd_l, keyboard.Key.cmd_r,
}


_VK_BY_NAME: dict[str, tuple[int, ...]] = {
    "ctrl": (0x11,), "control": (0x11,), "shift": (0x10,), "alt": (0x12,),
    "cmd": (0x5B, 0x5C), "win": (0x5B, 0x5C), "super": (0x5B, 0x5C),
}


def combo_vks(names: list[str]) -> list[tuple[int, ...]]:
    """Virtual-key groups for the combo's modifiers (either side satisfies a group)."""
    out = []
    for raw in names:
        vks = _VK_BY_NAME.get(raw.strip().lower())
        if vks:
            out.append(vks)
    return out


def combo_physically_down(vk_groups: list[tuple[int, ...]]) -> bool:
    """Ask the OS whether the combo is held right now.

    GetAsyncKeyState reads the physical key state directly, so it keeps answering when
    the low-level hook has been silently removed - which Windows does, without any
    error, to hooks it considers too slow under load. When that happens mid-hold the
    release event simply never arrives, and a dictation runs to the 120 s cutoff while
    the user stares at a red light. This is the second, hook-independent opinion.
    """
    import ctypes

    u32 = ctypes.WinDLL("user32")
    return all(any(u32.GetAsyncKeyState(vk) & 0x8000 for vk in vks) for vks in vk_groups)


_VK_BY_KEY: dict[object, tuple[int, ...]] = {
    keyboard.Key.ctrl: (0x11,), keyboard.Key.ctrl_l: (0xA2,), keyboard.Key.ctrl_r: (0xA3,),
    keyboard.Key.shift: (0x10,), keyboard.Key.shift_l: (0xA0,), keyboard.Key.shift_r: (0xA1,),
    keyboard.Key.alt: (0x12,), keyboard.Key.alt_l: (0xA4,), keyboard.Key.alt_r: (0xA5,),
    keyboard.Key.alt_gr: (0xA5,),
    keyboard.Key.cmd: (0x5B, 0x5C), keyboard.Key.cmd_l: (0x5B,), keyboard.Key.cmd_r: (0x5C,),
}

_user32 = None


def os_key_down(key) -> bool:
    """Whether Windows itself says this modifier is down right now.

    The listener's own record of held keys can go stale - a release it never saw - and a
    stale Ctrl turns the next lone Shift into "the combo". The OS is the referee. Keys we
    cannot look up are given the benefit of the doubt.
    """
    global _user32
    vks = _VK_BY_KEY.get(key)
    if not vks:
        return True
    if _user32 is None:
        import ctypes

        _user32 = ctypes.WinDLL("user32")
    return any(_user32.GetAsyncKeyState(vk) & 0x8000 for vk in vks)


# Windows auto-repeat starts within 1 s (the longest "repeat delay") and then repeats
# several times a second, so a key that is "already down" but has been silent longer than
# this is not repeating - it is a new press whose release we never saw.
_REPEAT_GAP_S = 1.5


def parse_combo(names: list[str], match_side: str = "either") -> tuple[set, str | None]:
    """Return (modifier keys, optional literal character) for a combo spec."""
    mods: set = set()
    literal: str | None = None
    for raw in names:
        name = raw.strip().lower()
        if name in _ALIASES:
            key = _ALIASES[name]
            if match_side in _SIDED:
                key = _SIDED[match_side].get(key, key)
            mods.add(key)
        elif len(name) == 1:
            literal = name
        else:
            _log.warning("unrecognised key in combo: %r", raw)
    return mods, literal


class HotkeyListener:
    def __init__(
        self,
        out: queue.Queue,
        combo: list[str],
        match_side: str = "either",
        fix_combo: list[str] | None = None,
        double_tap_ms: int = 450,
        ignore_synthetic: bool = True,
    ):
        self.out = out
        self.combo, _ = parse_combo(combo, match_side)
        self.fix_mods, self.fix_char = parse_combo(fix_combo or [], match_side)
        # For A-Z the virtual key code equals the uppercase ASCII value, and unlike the
        # character it does not change with the active keyboard layout.
        self.fix_vk = (
            ord(self.fix_char.upper())
            if self.fix_char and self.fix_char.isascii() and self.fix_char.isalpha()
            else None
        )
        self.double_tap_ms = double_tap_ms
        # Keystrokes other programs synthesise are not the user asking for anything. One
        # of them ended hands-free dictations mid-sentence (24.11.2026).
        self.ignore_synthetic = ignore_synthetic
        self._os_held = os_key_down          # replaced in tests, which press no real keys
        self._down: set = set()
        self._ghost: set = set()            # modifiers held down by synthetic input only
        # The last few key edges - modifiers by name, anything else just as "key" - so a
        # stop nobody asked for can be explained from the log afterwards.
        self._trace: collections.deque = collections.deque(maxlen=40)
        self._pressed_at: dict = {}         # key -> time of its latest key-down (auto-repeat check)
        self._active = False
        self._aborted = False
        self._muted = False
        self._last_release = 0.0
        self._last_event = time.monotonic()
        self._listener: keyboard.Listener | None = None

        if not self.combo:
            raise ValueError(f"hotkey combo {combo!r} contains no modifier keys")

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self._listener = keyboard.Listener(
            on_press=self._on_press, on_release=self._on_release, suppress=False
        )
        self._listener.start()
        names = "+".join(sorted(self._name(k) for k in self.combo))
        _log.info("listening for %s (hold to talk)", names)

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def seconds_since_event(self) -> float:
        """How long since the hook delivered anything at all."""
        return time.monotonic() - self._last_event

    def restart(self) -> None:
        """Reinstall the low-level hook after Windows silently removed it."""
        _log.warning("reinstalling the keyboard hook")
        try:
            self.stop()
        except Exception:
            pass
        self._down.clear()
        self._active = False
        self._aborted = False
        self.start()

    def prime_held(self) -> None:
        """Adopt a hold that began while the hook was dead.

        A freshly installed hook never sees the key-downs that already happened, so
        without this the hold that exposed the dead hook would itself be lost and the
        user would have to let go and press again.
        """
        self._last_event = time.monotonic()
        self._down |= set(self.combo)
        if not self._active:
            self._active = True
            self.out.put_nowait(events.HotkeyDown())

    def mute(self, on: bool) -> None:
        """Ignore key events, used while we synthesise our own keystrokes."""
        self._muted = on
        self._down.clear()          # on both edges: nothing seen around an injection is trusted
        if on:
            self._active = False

    def trace_text(self, limit: int = 12) -> str:
        """The latest key edges, newest last, as seconds before now."""
        now = time.monotonic()
        return ", ".join(
            f"{t - now:+.2f}s {name} {edge}{' (synthetic)' if synthetic else ''}"
            for t, edge, name, synthetic in list(self._trace)[-limit:]
        )

    def _note(self, edge: str, k, synthetic: bool) -> None:
        name = self._name(k) if k in _MODIFIERS else "key"
        self._trace.append((time.monotonic(), edge, name, synthetic))

    def _confirmed(self, mods: set, just_pressed) -> bool:
        """Check with the OS that the rest of a combo is really held; forget what is not."""
        stale = {m for m in mods if m != just_pressed and not self._os_held(m)}
        if not stale:
            return True
        self._down -= stale
        names = "+".join(sorted(self._name(m) for m in stale))
        self.out.put_nowait(events.Ignored(reason=f"{names} was not actually held"))
        return False

    @property
    def alive(self) -> bool:
        return self._listener is not None and self._listener.running

    # -- callbacks (must stay trivial) --------------------------------------

    def _canonical(self, key):
        try:
            return self._listener.canonical(key) if self._listener else key
        except Exception:
            return key

    def _on_press(self, key, injected: bool = False) -> None:
        self._last_event = time.monotonic()
        if self._muted:
            return
        k = self._canonical(key)
        self._note("down", k, injected)

        if injected and self.ignore_synthetic:
            # Say so once when synthetic input alone would have made the combo, so the
            # log shows what was fended off.
            if k in _MODIFIERS and k not in self._ghost:
                self._ghost.add(k)
                if self.combo <= (self._down | self._ghost) and not self._active:
                    self.out.put_nowait(events.Ignored(reason="synthetic key press"))
            return

        now = time.monotonic()
        last = self._pressed_at.get(k, 0.0)
        self._pressed_at[k] = now
        if k in self._down and now - last < _REPEAT_GAP_S:
            return                                  # key auto-repeat
        # A key "still down" but silent for longer than auto-repeat allows is a fresh press
        # whose release we never saw (an elevated window had focus, the screen was locked...).
        # Dropping it as auto-repeat killed Ctrl+Shift+Z until a restart (18.11.2026).
        self._down.add(k)

        if key == keyboard.Key.esc and self._active:
            self.out.put_nowait(events.CancelRequested())
            return

        is_modifier = k in _MODIFIERS
        if not is_modifier:
            # A letter joined the combo, so this is an application shortcut.
            if self._active:
                self._active = False
                self._aborted = True
                self.out.put_nowait(events.Aborted(reason="shortcut"))
            # The RAW key, not the canonical one: canonical() drops the virtual key code, so
            # the layout-proof vk match never ran and Hebrew 'ז' failed the 'z' comparison.
            if (
                self.fix_mods
                and self.fix_mods <= self._down
                and self._matches_fix(key)
                and self._confirmed(self.fix_mods, None)
            ):
                self.out.put_nowait(events.FixRequested())
            return

        if self.combo <= self._down and not self._active and not self._aborted:
            if not self._confirmed(self.combo, k):
                return
            self._active = True
            # A second tap shortly after the first means hands-free mode rather than
            # another push-to-talk press.
            gap_ms = (time.monotonic() - self._last_release) * 1000
            if 0 < gap_ms <= self.double_tap_ms:
                self._last_release = 0.0
                self.out.put_nowait(events.DoubleTap())
            else:
                self.out.put_nowait(events.HotkeyDown())

    def _on_release(self, key, injected: bool = False) -> None:
        self._last_event = time.monotonic()
        k = self._canonical(key)
        self._ghost.discard(k)
        if not self._muted:
            self._note("up", k, injected)
        # Forget the key even while muted. A key let go during our own injection used to
        # stay in _down forever, and every later press of it was dropped as auto-repeat -
        # Ctrl+Shift+Z went dead until Diktate was restarted (18.11.2026).
        self._down.discard(k)
        if self._muted:
            return

        if self._active and not (self.combo <= self._down):
            self._active = False
            self._last_release = time.monotonic()
            self.out.put_nowait(events.HotkeyUp())

        if self._aborted and not (self._down & _MODIFIERS):
            self._aborted = False

    def _matches_fix(self, key) -> bool:
        """Match the correction key by physical key, not by the character it produces.

        Matching on the character silently breaks under a non-Latin keyboard layout: with
        Hebrew active, the Z key reports 'ז', the comparison against 'z' fails, and the
        correction hotkey appears dead. The virtual key code is the same regardless of
        layout, so that is what we compare. The character is kept as a fallback for keys
        that report no vk.
        """
        if not self.fix_char:
            return False

        vk = getattr(key, "vk", None)
        if vk is not None and self.fix_vk is not None:
            return vk == self.fix_vk

        ch = getattr(key, "char", None)
        return bool(ch) and ch.lower() == self.fix_char

    @staticmethod
    def _name(key) -> str:
        return str(key).replace("Key.", "")
