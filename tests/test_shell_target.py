"""Text must never be sent to a window that cannot hold it.

A 51-second hands-free dictation transcribed perfectly, was "injected successfully" into
explorer.exe, and vanished - the desktop accepts keystrokes and discards them.
"""

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate import events  # noqa: E402
from diktate.asr.router import NetworkMonitor, ProviderRouter  # noqa: E402
from diktate.context.foreground import Target  # noqa: E402
from diktate.inject import clipboard  # noqa: E402
from diktate.learn.store import Store  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402
from diktate.state import Controller, Phase  # noqa: E402

from test_e2e import FakeAudio, FakeProvider, NoLlm, RecordingInjector  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


print("=== which windows can hold text ===")
cases = [
    ("Claude", Target("claude.exe", "", 1, 1, "Chrome_WidgetWin_1"), True),
    ("Notepad", Target("notepad.exe", "", 1, 1, "Notepad"), True),
    ("the desktop", Target("explorer.exe", "", 1, 1, "Progman"), False),
    ("the wallpaper layer", Target("explorer.exe", "", 1, 1, "WorkerW"), False),
    ("the taskbar", Target("explorer.exe", "", 1, 1, "Shell_TrayWnd"), False),
    ("an Explorer file window", Target("explorer.exe", "", 1, 1, "CabinetWClass"), True),
]
for label, target, expected in cases:
    check(label, target.accepts_text, expected)


class FakeForegroundShell:
    def __init__(self, target):
        self._t = target

    def current(self):
        return self._t


print("\n=== dictating with the desktop focused ===")
with tempfile.TemporaryDirectory() as tmp:
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 10
    cfg.audio.tail_ms = 20
    cfg.llm.enabled = False
    gl = Glossary(Path(tmp) / "g.jsonl")
    injector = RecordingInjector()
    store = Store(Path(tmp) / "t.db")

    ctrl = Controller(
        cfg=cfg, audio=FakeAudio(), router=ProviderRouter(
            {"fake": FakeProvider("a long and valuable dictation that must not be lost")},
            ["fake"], network=NetworkMonitor()),
        injector=injector, glossary=gl,
        pipeline_run=lambda t: pipeline.run(t, gl, cfg.post, cfg.inject),
        llm=NoLlm(), store=store,
        foreground=FakeForegroundShell(Target("explorer.exe", "", 9, 9, "Progman")),
    )

    clipboard.set_text("SOMETHING ELSE")
    ctrl.start()
    ctrl.queue.put_nowait(events.HotkeyDown())
    time.sleep(0.15)
    ctrl.queue.put_nowait(events.HotkeyUp())
    deadline = time.time() + 8
    while time.time() < deadline and ctrl._session is not None:
        time.sleep(0.05)
    time.sleep(3.0)          # the notice is held on screen before returning to idle
    ctrl.stop()

    check("nothing was thrown at the desktop", injector.injected, [])
    recovered = clipboard.get_text()
    check("transcript kept on the clipboard",
          "must not be lost" in (recovered or ""), True)
    check("back to idle afterwards", ctrl.phase, Phase.IDLE)
    store.close()

clipboard.set_text("")
print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("shell-target handling OK")
