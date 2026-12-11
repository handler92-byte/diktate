"""Application wiring and lifetimes.

Thread layout on Windows:
  main       - tkinter mainloop (tkinter cannot run anywhere else)
  tray       - pystray (safe off-main on Windows)
  hotkey     - pynput low-level keyboard hook
  controller - the state machine
  dictation  - one short-lived worker per utterance
  audio      - PortAudio callback
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time  # noqa: F401  (used by the restart path and the meter loop)

from . import config as cfgmod
from . import hotkey as hotkeymod
from .asr.base import AsrProvider
from .asr.groq import GroqProvider
from .asr.local_fw import FasterWhisperProvider
from .asr.router import NetworkMonitor, ProviderRouter
from .asr.soniox import SonioxProvider
from .audio.capture import AudioEngine
from .context import foreground
from .inject.injector import Injector, InjectorConfig
from .learn.store import Store
from .post import pipeline
from .post.glossary import Glossary
from .post.llm import LlmFormatter
from .state import Controller, Phase
from .ui.fixdialog import FixDialog
from .ui.overlay import NullOverlay, Overlay
from .ui.tray import Tray
from .util import logging as log

_log = log.get("app")

_MUTEX_NAME = "Global\\DiktateDictationSingleton"
_QUIT_EVENT_NAME = "Global\\DiktateDictationQuit"
PID_PATH = cfgmod.APP_DIR / "diktate.pid"


def _acquire_single_instance() -> bool:
    """Named mutex guard.

    Without this, a second daemon also grabs the hotkey and every dictation is injected
    twice, which looks like a transcription bug rather than a duplicate process.
    """
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    if not handle:
        return True
    ERROR_ALREADY_EXISTS = 183
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        return False
    _acquire_single_instance._handle = handle  # keep alive for process lifetime
    return True


def _release_single_instance() -> None:
    """Give the mutex up early so a child process can take it before we exit."""
    import ctypes

    handle = getattr(_acquire_single_instance, "_handle", None)
    if handle:
        try:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        except Exception:
            pass
        _acquire_single_instance._handle = None


def _spawn_detached() -> int:
    """Start the daemon with no console and no tie to the process that asked.

    `--restart` used to fall through into app.run() in the very console that issued it,
    so the daemon's lifetime was quietly chained to that window: close the window, the
    tray icon vanishes and dictation dies, with nothing logged because pythonw has
    nowhere to complain. Exactly that stranded the PC install on its first day.
    """
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    exe = pythonw if pythonw.exists() else Path(sys.executable)
    DETACHED_PROCESS, CREATE_NEW_PROCESS_GROUP = 0x00000008, 0x00000200
    subprocess.Popen(
        [str(exe), str(root / "run.pyw")],
        cwd=str(root),
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    print("started a fresh instance in the background")
    return 0


def _build_stamp() -> str:
    """Newest source timestamp, so the log shows which code is actually running.

    A long-lived process keeps the code it started with. Without this, a restart that was
    silently refused looks identical in the log to one that worked.
    """
    from pathlib import Path

    try:
        newest = max(p.stat().st_mtime for p in Path(__file__).parent.rglob("*.py"))
        from datetime import datetime
        return datetime.fromtimestamp(newest).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return "unknown"


def _warn_already_running() -> None:
    """Say so visibly.

    Launched via pythonw there is no console, so printing this goes nowhere: the user sees
    a restart that appears to work while the old process - and the old code - keeps
    running. A dialog is the only way the message actually arrives.
    """
    import ctypes

    message = (
        "Diktate is already running.\n\n"
        "Quit it from the system tray first, or run:\n"
        "    python -m diktate --restart"
    )
    print(message, file=sys.stderr)
    try:
        MB_ICONWARNING, MB_SETFOREGROUND = 0x30, 0x10000
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        # Timeout after a minute. A refused pythonw launch otherwise blocks on this
        # dialog until someone clicks OK - and the dialog is easy to never notice, so
        # two ghost pythonw processes sit there indefinitely (seen on the PC install).
        user32.MessageBoxTimeoutW(
            None, message, "Diktate", MB_ICONWARNING | MB_SETFOREGROUND, 0, 60_000
        )
    except Exception:
        pass


def _running_pid() -> int | None:
    try:
        pid = int(PID_PATH.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return pid or None


def _is_live_instance(pid: int) -> bool:
    """Confirm a PID really is a Diktate daemon before doing anything to it.

    Searching for the process by command line instead was a bad idea and actively harmful:
    the project directory is itself called "diktate", so every Python process launched from
    it matched - including the test scripts. Two launches found each other and terminated
    each other. The PID file is now the only source of truth, and this checks that the
    recorded PID has not been recycled by an unrelated program.
    """
    if not pid or pid == os.getpid():
        return False
    # Queried directly through Win32 rather than by shelling out to PowerShell. Spawning
    # a shell here delayed startup by the better part of a minute - every --restart paid
    # for a PowerShell process just to read one process's image name.
    import ctypes
    from ctypes import wintypes

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
    )
    k32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    handle = None
    try:
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False                    # no such process: the PID file is stale
        buf = ctypes.create_unicode_buffer(512)
        size = wintypes.DWORD(512)
        if not k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return False
        image = buf.value.lower()
        # The PID must belong to a Python interpreter. The command line is not readable
        # this cheaply, but a recycled PID landing on another Python process and being
        # mistaken for ours is far less likely than the startup delay this removes.
        return image.endswith("python.exe") or image.endswith("pythonw.exe")
    except Exception:
        return False
    finally:
        if handle:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass


def stop_running(timeout_s: float = 6.0) -> bool:
    """Ask a running instance to exit, falling back to terminating it."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    EVENT_MODIFY_STATE = 0x0002
    event = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, _QUIT_EVENT_NAME)
    if event:
        kernel32.SetEvent(event)
        kernel32.CloseHandle(event)

    pid = _running_pid()
    if pid and not _is_live_instance(pid):
        PID_PATH.unlink(missing_ok=True)     # stale file from a crash or an old build
        pid = None
    if not pid:
        return bool(event)

    SYNCHRONIZE, PROCESS_TERMINATE = 0x00100000, 0x0001
    handle = kernel32.OpenProcess(SYNCHRONIZE | PROCESS_TERMINATE, False, pid)
    if not handle:
        PID_PATH.unlink(missing_ok=True)
        return True                      # already gone

    WAIT_OBJECT_0 = 0
    exited = kernel32.WaitForSingleObject(handle, int(timeout_s * 1000)) == WAIT_OBJECT_0
    if not exited:
        kernel32.TerminateProcess(handle, 0)
        kernel32.WaitForSingleObject(handle, 3000)
    kernel32.CloseHandle(handle)
    PID_PATH.unlink(missing_ok=True)
    return True


def _watch_for_quit(app: "App") -> None:
    """Exit cleanly when another launch asks us to stand down."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    event = kernel32.CreateEventW(None, True, False, _QUIT_EVENT_NAME)
    if not event:
        return
    kernel32.WaitForSingleObject(event, 0xFFFFFFFF)
    kernel32.CloseHandle(event)
    _log.info("quit requested by another instance")
    app.stop()


class App:
    def __init__(self, cfg: cfgmod.Config):
        self.cfg = cfg
        self._stopping = threading.Event()

        cfgmod.ensure_dirs()
        self.store = Store(cfgmod.DB_PATH)
        self.glossary = Glossary(
            cfgmod.GLOSSARY_PATH,
            min_alias_len=cfg.post.min_alias_len,
            max_weight=cfg.learn.max_weight,
        )
        self.llm = LlmFormatter(cfg.llm)

        self.audio = AudioEngine(
            sample_rate=cfg.audio.sample_rate,
            blocksize=cfg.audio.blocksize,
            channels=cfg.audio.channels,
            device=cfg.audio.device_index,
            preroll_ms=cfg.audio.preroll_ms,
        )

        self.injector = Injector(
            InjectorConfig(
                strategy=cfg.inject.strategy,
                space_between=cfg.inject.space_between,
                continue_window_s=cfg.inject.continue_window_s,
                type_threshold=cfg.inject.type_threshold,
                chunk_chars=cfg.inject.chunk_chars,
                chunk_delay_ms=cfg.inject.chunk_delay_ms,
                paste_settle_ms=cfg.inject.paste_settle_ms,
                clipboard_retries=cfg.inject.clipboard_retries,
                verify_clipboard=cfg.inject.verify_clipboard,
                force_type=tuple(a.lower() for a in cfg.inject.force_type),
                force_paste=tuple(a.lower() for a in cfg.inject.force_paste),
            )
        )

        self.router = self._build_router()

        self.overlay = (
            Overlay(show_partials=cfg.ui.overlay_partials) if cfg.ui.overlay else NullOverlay()
        )

        self.hotkey = hotkeymod.HotkeyListener(
            out=None,  # replaced below once the controller exists
            combo=cfg.hotkey.combo,
            match_side=cfg.hotkey.match_side,
            fix_combo=cfg.hotkey.fix_last_combo,
            double_tap_ms=cfg.hotkey.double_tap_ms,
            ignore_synthetic=cfg.hotkey.ignore_synthetic_keys,
        )

        self.fix_dialog = (
            FixDialog(self.overlay.root, self.overlay.submit)
            if isinstance(self.overlay, Overlay)
            else None
        )

        self.controller = Controller(
            cfg=cfg,
            audio=self.audio,
            router=self.router,
            injector=self.injector,
            glossary=self.glossary,
            pipeline_run=self._run_pipeline,
            llm=self.llm,
            store=self.store,
            foreground=foreground,
            on_phase=self._on_phase,
            on_partial=self._on_partial,
            hotkey=self.hotkey,
            fix_dialog=self.fix_dialog,
        )
        self.hotkey.out = self.controller.queue

        self.tray = Tray(
            on_quit=self.stop,
            on_toggle_enabled=self._toggle_enabled,
            on_pin_engine=self._pin_engine,
            engine_names=list(self.router.providers.keys()),
            on_open=self._open_path,
            status_text=self._status_text,
            is_enabled=lambda: self.controller.enabled,
            current_engine=lambda: self.router.pinned,
        )

    # -- construction helpers ----------------------------------------------

    def _build_router(self) -> ProviderRouter:
        hints = tuple(self.cfg.asr.language_hints)
        providers: dict[str, AsrProvider] = {
            "soniox": SonioxProvider(self.cfg.asr.soniox, hints),
            "groq": GroqProvider(self.cfg.asr.groq, hints),
            "local_fw": FasterWhisperProvider(self.cfg.asr.local_fw, hints),
        }
        return ProviderRouter(
            providers=providers,
            chain=list(self.cfg.asr.chain),
            cooldown_s=self.cfg.asr.cooldown_s,
            network=NetworkMonitor(),
        )

    def _run_pipeline(self, text: str):
        return pipeline.run(text, self.glossary, self.cfg.post, self.cfg.inject)

    # -- callbacks ----------------------------------------------------------

    def _on_phase(self, phase: Phase, detail: str) -> None:
        self.tray.set_phase(phase.value, detail)
        if phase in (Phase.IDLE,):
            self.overlay.hide()
        else:
            self.overlay.set_state(phase.value, detail)

    def _on_partial(self, text: str) -> None:
        self.overlay.set_state("listening", text)

    def _toggle_enabled(self) -> bool:
        state = self.controller.toggle_enabled()
        self.tray.set_phase(self.controller.phase.value)
        self.tray.refresh()
        return state

    def _pin_engine(self, name: str | None) -> None:
        self.router.pin(name)
        self.tray.refresh()

    def _status_text(self) -> str:
        usable = [n for n, ok, _ in self.router.status() if ok]
        if not usable:
            return "No speech engine available - check API keys"
        stats = self.store.latency_percentiles(7)
        if stats:
            return f"{usable[0]} · p50 {int(stats['p50'])}ms · {int(stats['n'])} today"
        return f"Ready · {usable[0]}"

    def _open_path(self, what: str) -> None:
        target = {
            "glossary": cfgmod.GLOSSARY_PATH,
            "config": cfgmod.CONFIG_PATH,
            "logs": cfgmod.LOG_DIR,
        }[what]
        try:
            if what == "glossary" and not target.exists():
                target.write_text("", encoding="utf-8")
            if what == "config" and not target.exists():
                write_default_config(target)
            os.startfile(str(target))  # noqa: S606
        except Exception as exc:
            _log.warning("could not open %s: %s", target, exc)

    # -- level meter --------------------------------------------------------

    def _flash_warning(self, text: str, seconds: float = 8.0) -> None:
        """Show a transient overlay notice outside any dictation."""
        self.overlay.set_state("error", text)

        def _hide() -> None:
            time.sleep(seconds)
            if self.controller.phase is Phase.IDLE:
                self.overlay.hide()

        threading.Thread(target=_hide, name="overlay-notice", daemon=True).start()

    def _check_hook(self, now: float) -> None:
        """Reinstall the keyboard hook when it provably missed a hold.

        Windows removes a low-level hook it considers slow, silently. The test is the
        one thing a dead hook cannot fake: the OS says the whole combo is physically
        down, has been for 1.5 s, and the hook reported nothing in that time. (A live
        hook hears a held modifier auto-repeat many times a second, after a typematic
        delay of at most 1 s - hence 1.5.) The earlier test - user active, hook quiet
        for 90 s - fired on every stretch of mouse-only work and reinstalled a
        perfectly healthy hook every few minutes.

        A wrong verdict is cheap: the reinstall takes milliseconds, and re-announcing
        a hold the controller already knows about is ignored.
        """
        if not hotkeymod.combo_physically_down(self._hook_vks):
            self._combo_down_since = None
            return
        if self._combo_down_since is None:
            self._combo_down_since = now
            return
        if (
            now - self._combo_down_since >= 1.5
            and self.hotkey.seconds_since_event() >= 1.5
            and now - self._last_hook_revive >= 30.0
        ):
            self._last_hook_revive = now
            _log.warning("the combo is held but the keyboard hook reported nothing")
            self.hotkey.restart()
            self.hotkey.prime_held()    # make this very hold start the dictation

    def _meter_loop(self) -> None:
        last_check = 0.0
        last_hook_poll = 0.0
        self._mic_dead_warned = False
        self._hook_vks = hotkeymod.combo_vks(self.cfg.hotkey.combo)
        self._combo_down_since: float | None = None
        self._last_hook_revive = 0.0
        while not self._stopping.is_set():
            if self.audio.armed:
                self.overlay.set_level(self.audio.level)
            now = time.monotonic()
            if self._hook_vks and now - last_hook_poll >= 0.2:
                last_hook_poll = now
                try:
                    self._check_hook(now)
                except Exception:
                    _log.debug("hook liveness check failed", exc_info=True)
            # Doubles as the audio liveness monitor, so a stream killed by standby is
            # revived within seconds of waking rather than at the next failed dictation.
            if now - last_check >= 3.0:
                last_check = now
                try:
                    # More patient than a starting dictation: a stall of a few seconds
                    # on a busy machine usually passes without a restart.
                    self.audio.ensure_alive(max_silence=4.0)
                    # Surface a system-level mic wedge instead of letting the user
                    # discover it by dictating into nothing. Once per episode; the
                    # flag drops by itself the moment real audio flows again.
                    if self.audio.system_dead:
                        if not self._mic_dead_warned and self.controller.phase is Phase.IDLE:
                            self._mic_dead_warned = True
                            self._flash_warning(
                                "Mic not responding — restart audio service or reboot"
                            )
                    else:
                        self._mic_dead_warned = False
                except Exception:
                    _log.debug("audio liveness check failed", exc_info=True)
            time.sleep(0.05)

    # -- lifecycle ----------------------------------------------------------

    def start(self) -> None:
        self._report_readiness()

        try:
            self.audio.start()
        except Exception as exc:
            # Not fatal: the audio service may simply not be up yet after a boot. The
            # monitor keeps retrying and the overlay says so if it stays down.
            _log.error("microphone unavailable at startup (will keep retrying): %s", exc)
        self.controller.start()
        self.hotkey.start()
        self.tray.start()

        threading.Thread(target=self._meter_loop, name="meter", daemon=True).start()
        threading.Thread(target=self._warmup, name="warmup", daemon=True).start()

        combo = "+".join(self.cfg.hotkey.combo)
        _log.info(
            "Diktate ready - hold %s to dictate  [pid %d, build %s]",
            combo, os.getpid(), _build_stamp(),
        )

    def _warmup(self) -> None:
        self.router.network.refresh_async()
        for name, provider in self.router.providers.items():
            ok, _ = provider.available()
            if not ok:
                continue
            if provider.requires_network or (
                name == "local_fw" and self.cfg.asr.local_fw.preload_on_start
            ):
                try:
                    provider.warmup()
                except Exception as exc:
                    _log.debug("warmup %s: %s", name, exc)
        if self.llm.available()[0]:
            self.llm.warmup()

    def _report_readiness(self) -> None:
        for name, ok, reason in self.router.status():
            _log.info("engine %-9s %s%s", name, "ready" if ok else "unavailable",
                      "" if ok else f" ({reason})")
        ok, reason = self.llm.available()
        _log.info("llm cleanup %s%s", "enabled" if ok else "off", "" if ok else f" ({reason})")

    def run(self) -> None:
        self.start()
        try:
            if isinstance(self.overlay, Overlay):
                self.overlay.root.mainloop()   # blocks on the main thread
            else:
                while not self._stopping.wait(0.5):
                    pass
        except KeyboardInterrupt:
            pass
        finally:
            self.stop()

    def stop(self) -> None:
        if self._stopping.is_set():
            return
        self._stopping.set()
        _log.info("shutting down")
        for closer in (
            self.hotkey.stop,
            self.controller.stop,
            self.audio.stop,
            self.tray.stop,
            self.overlay.destroy,
        ):
            try:
                closer()
            except Exception:
                pass
        # Only persist if something was actually learned this session. Saving
        # unconditionally on exit means a bad load gets written back as the new truth.
        try:
            if self.glossary.dirty:
                self.glossary.save()
        except Exception:
            pass
        try:
            self.store.close()
        except Exception:
            pass
        try:
            from .app import PID_PATH as _pid
            _pid.unlink(missing_ok=True)
        except Exception:
            pass


DEFAULT_CONFIG = """\
# Diktate configuration. Edit and restart.
# Every value here is optional; anything omitted uses the built-in default.

[hotkey]
# Hold these together to dictate. Ctrl+Shift avoids the AltGr clash that Ctrl+Alt has on
# Hebrew keyboard layouts, and leaves Wispr Flow's Ctrl+Win free if you still have it.
combo = ["ctrl", "shift"]
min_hold_ms = 250          # shorter presses are treated as incidental, not speech
max_utterance_s = 120

[audio]
# device_index = 1         # run `python -m diktate --devices` to list inputs
preroll_ms = 600           # captures speech that starts before the keys register
always_on = true           # false = mic indicator off when idle, but clipped first words

[asr]
chain = ["soniox", "groq", "local_fw"]
language_hints = ["en", "he"]

[asr.soniox]
model = "stt-rt-v6"

# Optional background for the speech engine: 2-8 short pairs describing who is speaking
# and about what. Write values in the language (and script) they are spoken in.
# [asr.soniox.context]
# domain = "family law"
# people = "Dana Levi, Yossi Cohen"

[asr.groq]
model = "whisper-large-v3"   # better Hebrew than turbo, same 10s minimum billing

[asr.local_fw]
# Measured here on 4.4s of speech: base 2.5s (inaccurate), small 6.0s,
# medium 10.2s, large-v3-turbo 13.2s. Offline is a fallback, not a daily driver.
model = "small"
cpu_threads = 8
preload_on_start = false     # true costs ~10s at startup, saves it on first offline use

[llm]
# Cleanup pass through Claude: punctuation, capitalisation, filler words.
# Costs ~1.1s on top of transcription. Set enabled = false if you would rather have
# the text appear instantly and tidy it yourself.
enabled = true
model = "claude-haiku-4-5"
timeout_ms = 2500            # on timeout the raw transcript is inserted instead
skip_if_chars_lt = 40
skip_apps = ["code.exe", "windowsterminal.exe", "cmd.exe", "powershell.exe", "pwsh.exe"]

[inject]
strategy = "hybrid"          # hybrid | type | paste
type_threshold = 25          # at or below this many characters, type instead of paste
rtl_mark = "auto"            # keeps Hebrew lines starting with an English word RTL
force_type = []              # e.g. ["windowsterminal.exe"] if paste misbehaves there
force_paste = []

[storage]
keep_audio = false           # Diktate does not retain recordings by default
keep_history_days = 365

[ui]
overlay = true
overlay_partials = true
"""


def write_default_config(path=None) -> None:
    path = path or cfgmod.CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(DEFAULT_CONFIG, encoding="utf-8")


def _startup_shortcut(remove: bool = False) -> int:
    """Add or remove a Start-menu Startup shortcut so Diktate runs at login."""
    from pathlib import Path

    startup = (
        Path(os.environ["APPDATA"])
        / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup"
    )
    link = startup / "Diktate.lnk"

    if remove:
        if link.exists():
            link.unlink()
            print(f"removed {link}")
        else:
            print("no startup shortcut installed")
        return 0

    root = Path(__file__).resolve().parent.parent
    pythonw = root / ".venv" / "Scripts" / "pythonw.exe"
    if not pythonw.exists():
        pythonw = Path(sys.executable).with_name("pythonw.exe")

    try:
        import win32com.client

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(link))
        shortcut.TargetPath = str(pythonw)
        # Quiet when it loses the login race to the watchdog task: both fire after a
        # reboot, and the loser used to greet the user with "already running".
        shortcut.Arguments = f'"{root / "run.pyw"}" --quiet-if-running'
        shortcut.WorkingDirectory = str(root)
        shortcut.Description = "Diktate dictation"
        shortcut.Save()
    except Exception as exc:
        print(f"could not create shortcut: {exc}", file=sys.stderr)
        return 1

    print(f"installed {link}\nDiktate will start automatically at login.")
    return 0


def _doctor(cfg: cfgmod.Config) -> int:
    """Print a readiness report: keys, engines, microphone, vocabulary."""
    from .audio.capture import default_input_name

    ok_mark, bad_mark, warn_mark = "[ ok ]", "[FAIL]", "[warn]"
    problems = 0

    print("Diktate readiness check\n" + "=" * 46)

    print("\nAPI keys")
    keys = [
        # Read the variable names from config rather than assuming the defaults, so
        # pointing a provider at its own dedicated key still reports accurately.
        (cfg.asr.soniox.api_key_env, "fastest engine, best Hebrew/English mixing"),
        (cfg.asr.groq.api_key_env, "cheap fallback engine"),
        (cfg.llm.api_key_env, "Claude cleanup pass"),
    ]
    llm_env = cfg.llm.api_key_env
    have_any_cloud = False
    for env, purpose in keys:
        present = bool(cfgmod.api_key(env))
        if present and env != llm_env:
            have_any_cloud = True
        # Never FAIL on a missing key: the offline engine can carry the app on its own.
        mark = ok_mark if present else warn_mark
        print(f"  {mark} {env:20s} {'set' if present else 'not set':8s}  {purpose}")

    print("\nSpeech engines")
    app_probe = App.__new__(App)
    app_probe.cfg = cfg
    router = App._build_router(app_probe)
    usable = 0
    for name, ready, reason in router.status():
        provider = router.providers[name]
        # A key that exists but is rejected looks healthy right up until the first
        # dictation, which then quietly falls back to a much slower engine. Check it now.
        if ready and hasattr(provider, "verify_key"):
            valid, why = provider.verify_key()
            if not valid:
                ready, reason = False, why
                problems += 1
        print(f"  {ok_mark if ready else warn_mark} {name:10s} {'ready' if ready else reason}")
        usable += int(ready)
    if not usable:
        problems += 1
        print(f"  {bad_mark} no usable engine - set SONIOX_API_KEY or GROQ_API_KEY,")
        print("         or run: pip install faster-whisper   (offline, slower)")

    if cfg.llm.enabled:
        print("\nCleanup pass")
        formatter = LlmFormatter(cfg.llm)
        valid, why = formatter.verify_key()
        if valid:
            print(f"  {ok_mark} {cfg.llm.model} reachable using {cfg.llm.api_key_env}")
        else:
            # Not fatal: dictation still works, the raw transcript is simply inserted.
            print(f"  {warn_mark} {why}")
            print("         dictation still works; transcripts just skip the cleanup pass")

    print("\nMicrophone")
    try:
        print(f"  {ok_mark} default input: {default_input_name()}")
    except Exception as exc:
        problems += 1
        print(f"  {bad_mark} no input device: {exc}")

    print("\nVocabulary")
    if cfgmod.GLOSSARY_PATH.exists():
        gloss = Glossary(cfgmod.GLOSSARY_PATH)
        aliased = sum(1 for t in gloss.all_terms() if t.aliases)
        print(f"  {ok_mark} {len(gloss)} terms ({aliased} with auto-corrections)")
    else:
        print(f"  {warn_mark} none yet - run: python -m diktate --seed-glossary")

    # A config file written by an older build keeps its values forever - the app only
    # writes defaults when no file exists. Surface anything left behind rather than let it
    # quietly degrade behaviour, as a stale 1200 ms LLM timeout once did.
    stale = []
    fresh = cfgmod.Config()
    for label, current, recommended, why in (
        ("llm.timeout_ms", cfg.llm.timeout_ms, fresh.llm.timeout_ms,
         "below this, roughly half the cleanup calls are cut off"),
        ("asr.local_fw.model", cfg.asr.local_fw.model, fresh.asr.local_fw.model,
         "measured faster on this machine"),
        ("asr.local_fw.cpu_threads", cfg.asr.local_fw.cpu_threads, fresh.asr.local_fw.cpu_threads,
         "8 threads beat 4 in every measurement here"),
    ):
        if current != recommended:
            stale.append(f"    {label} = {current!r}, recommended {recommended!r} - {why}")
    if stale:
        print("\nSettings lagging the current defaults")
        for line in stale:
            print(line)
        print(f"    edit {cfgmod.CONFIG_PATH}")

    print("\nSettings")
    print(f"  hotkey        {' + '.join(cfg.hotkey.combo)}  (hold to talk)")
    print(f"  llm cleanup   {'on' if cfg.llm.enabled else 'off'} ({cfg.llm.model})")
    print(f"  keep audio    {'yes' if cfg.storage.keep_audio else 'no'}")
    print(f"  config        {cfgmod.CONFIG_PATH}")

    if problems:
        print(f"\n{problems} blocking problem(s). See setup instructions in README.md.")
        return 1
    if not have_any_cloud:
        print("\nReady, but offline-only. Add SONIOX_API_KEY for fast cloud transcription.")
        return 0
    print("\nReady to dictate.")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    # The Windows console defaults to a legacy codepage, so printing a Hebrew transcript
    # raises UnicodeEncodeError and takes the whole command down mid-listing.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass

    # The network's content filter (Techloq) re-signs HTTPS with its own root, which is in
    # the Windows store but not in certifi's bundle - so httpx/huggingface downloads failed
    # verification and the offline model could never be fetched. Use the Windows store.
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:
        pass

    cfgmod.ensure_dirs()
    cfg, warnings = cfgmod.load()
    logger = log.setup(cfgmod.LOG_DIR, cfg.log_level, console="--console" in argv)

    # A native crash leaves no Python traceback and, under pythonw, no output at all - the
    # process simply disappears. This keeps the C-level stack so the next one is
    # diagnosable rather than a mystery.
    try:
        import faulthandler

        _crash_log = open(cfgmod.LOG_DIR / "crash.log", "a", buffering=1, encoding="utf-8")
        faulthandler.enable(file=_crash_log, all_threads=True)
        main._crash_log = _crash_log      # keep the handle alive
    except Exception:
        pass
    for warning in warnings:
        logger.warning(warning)

    if "--devices" in argv:
        from .audio.capture import list_input_devices, default_input_name
        print(f"default input: {default_input_name()}\n")
        for idx, name, ch in list_input_devices():
            print(f"  [{idx:2d}] {name} ({ch} ch)")
        return 0

    if "--check" in argv:
        return _doctor(cfg)

    if "--recover" in argv:
        import sqlite3

        n = 5
        if "--last" in argv:
            try:
                n = int(argv[argv.index("--last") + 1])
            except (IndexError, ValueError):
                pass
        needle = ""
        if "--find" in argv:
            try:
                needle = argv[argv.index("--find") + 1]
                n = max(n, 40)      # searching should look further back than the default
            except IndexError:
                pass

        try:
            conn = sqlite3.connect(f"file:{cfgmod.DB_PATH.as_posix()}?mode=ro", uri=True)
            if needle:
                # Search the raw transcript as well as the inserted text: a word may have
                # been reworded by the cleanup pass but still be present in what was heard.
                rows = conn.execute(
                    "SELECT ts_utc, app_exe, injected_text FROM dictation "
                    "WHERE injected_text IS NOT NULL "
                    "AND (injected_text LIKE ? OR asr_text LIKE ?) "
                    "ORDER BY id DESC LIMIT ?",
                    (f"%{needle}%", f"%{needle}%", n),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT ts_utc, app_exe, injected_text FROM dictation "
                    "WHERE injected_text IS NOT NULL ORDER BY id DESC LIMIT ?", (n,)
                ).fetchall()
            conn.close()
        except Exception as exc:
            print(f"could not read history: {exc}", file=sys.stderr)
            return 1

        if not rows:
            print(f"nothing found matching {needle!r}" if needle else "no dictations recorded yet")
            return 0

        for ts, app, text in rows:
            print("=" * 76)
            print(f"{ts}  ->  {app or '?'}   ({len(text)} chars)")
            print("=" * 76)
            print(text)
            print()
        print(f"{len(rows)} result(s).  --recover --last 20   or   --recover --find \"word\"")
        return 0

    if "--cost" in argv:
        from .costs import report

        days = 30
        if "--days" in argv:
            try:
                days = int(argv[argv.index("--days") + 1])
            except (IndexError, ValueError):
                pass
        print(report(cfgmod.DB_PATH, days))
        return 0

    if "--install-startup" in argv or "--uninstall-startup" in argv:
        return _startup_shortcut(remove="--uninstall-startup" in argv)

    if "--learn-from-wispr" in argv:
        from .learn.import_wispr import run as import_run

        gloss = Glossary(cfgmod.GLOSSARY_PATH)
        before = len(gloss)
        min_count = 2
        if "--min-count" in argv:
            try:
                min_count = int(argv[argv.index("--min-count") + 1])
            except (IndexError, ValueError):
                pass

        print("Mining your Wispr Flow edit history...\n")
        rep = import_run(gloss, min_count=min_count)
        print(f"  dictations you edited      {rep.edited_rows}")
        print(f"  distinct corrections found {rep.candidates}")
        print(f"  seen {min_count}+ times and safe   {rep.promoted}")
        print(f"  rejected as unsafe         {rep.rejected}")
        print(f"\nvocabulary: {before} -> {len(gloss)} terms")

        if rep.samples:
            print("\nlearned:")
            for observed, corrected, count in rep.samples:
                print(f"  {observed!r} -> {corrected!r}  (seen {count}x)")
        if rep.rejected_samples:
            print("\nrejected (would have damaged ordinary text):")
            for observed, corrected, why in rep.rejected_samples:
                print(f"  {observed!r} -> {corrected!r}: {why}")
        return 0

    if "--seed-glossary" in argv:
        from pathlib import Path
        from .post.glossary import seed_from_wispr

        gloss = Glossary(cfgmod.GLOSSARY_PATH)
        wispr_db = Path(os.environ["APPDATA"]) / "Wispr Flow" / "flow.sqlite"
        n = seed_from_wispr(wispr_db, gloss)
        print(f"seeded {n} terms into {cfgmod.GLOSSARY_PATH}")
        return 0

    if "--stop" in argv or "--restart" in argv:
        stopped = stop_running()
        print("stopped the running instance" if stopped else "nothing was running")
        if "--stop" in argv:
            return 0
        # Wait for the mutex to actually be released rather than guessing at a delay.
        # A fixed sleep loses the race intermittently, and the restart is then refused
        # while the user believes it succeeded.
        deadline = time.time() + 8
        while time.time() < deadline:
            if _acquire_single_instance():
                break
            time.sleep(0.15)
        else:
            logger.error("previous instance did not release its lock")
            _warn_already_running()
            return 1
        _release_single_instance()      # hand the mutex to the detached child
        return _spawn_detached()
    elif not _acquire_single_instance():
        if "--quiet-if-running" in argv:
            return 0        # watchdog probe: an instance is alive, nothing to do
        logger.error("Diktate is already running")
        _warn_already_running()
        return 1

    write_default_config()
    try:
        PID_PATH.write_text(str(os.getpid()), encoding="utf-8")
    except OSError:
        pass

    app = App(cfg)
    threading.Thread(target=_watch_for_quit, args=(app,), name="quit-watch", daemon=True).start()

    if "--smoke" in argv:
        # Boot every subsystem, hold briefly, shut down. Verifies the tray/overlay/Tk
        # threading arrangement without needing anyone to press the hotkey.
        seconds = 8.0
        logger.info("smoke test: running for %.0fs", seconds)
        threading.Timer(seconds, app.stop).start()
        app.run()
        logger.info("smoke test complete")
        print("smoke test complete - see log for details")
        return 0

    app.run()
    return 0
