"""End-to-end test of the dictation loop with a fake speech engine.

Exercises hotkey event -> audio capture -> router -> pipeline -> injection -> store,
substituting a scripted ASR provider and a recording injector so nothing is typed into the
user's actual windows and no API keys are needed.
"""

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate import events  # noqa: E402
from diktate.asr.base import AsrProvider, AsrRequest, Health, TranscriptResult  # noqa: E402
from diktate.asr.router import NetworkMonitor, ProviderRouter  # noqa: E402
from diktate.context.foreground import Target  # noqa: E402
from diktate.inject.injector import InjectResult, Strategy  # noqa: E402
from diktate.learn.store import Store  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402
from diktate.state import Controller, Phase  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


# --- doubles ------------------------------------------------------------------

class FakeProvider(AsrProvider):
    name = "fake"
    supports_streaming = False
    requires_network = False

    def __init__(self, text="", fail=False):
        self.text = text
        self.fail = fail
        self.seen_terms: tuple[str, ...] = ()
        self.audio_bytes = 0

    def available(self):
        return True, ""

    def health(self):
        return Health.OK

    def transcribe(self, pcm, req: AsrRequest):
        from diktate.asr.base import AsrUnavailable
        self.seen_terms = req.glossary_terms
        self.audio_bytes = len(pcm)
        if self.fail:
            raise AsrUnavailable("simulated outage")
        return TranscriptResult(text=self.text, provider=self.name, model="fake-1")


class RecordingInjector:
    def __init__(self):
        self.injected: list[str] = []

    def inject(self, text, target=None):
        self.injected.append(text)
        return InjectResult(ok=True, strategy=Strategy.TYPE)


class FakeAudio:
    """Stands in for AudioEngine; yields a fixed number of silent frames."""

    def __init__(self, frames=20):
        import queue
        self.frames = queue.Queue()
        self._n = frames
        self.armed = False
        self.level = 0.0

    def arm(self, include_preroll=True):
        self.armed = True
        for _ in range(self._n):
            self.frames.put_nowait(b"\x00\x00" * 512)

    def disarm(self):
        self.armed = False

    def drain(self, timeout=0.0):
        out = bytearray()
        while not self.frames.empty():
            out.extend(self.frames.get_nowait())
        return bytes(out)


class FakeForeground:
    def __init__(self, exe="notepad.exe"):
        self._t = Target(exe=exe, title="Untitled", hwnd=1, pid=42)

    def current(self):
        return self._t


class NoLlm:
    def should_skip(self, text, app_exe):
        return "disabled in test"

    def format(self, text, terms=()):
        return text, 0, "ok"


def build(text, tmp, app_exe="notepad.exe", provider=None):
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 10
    cfg.audio.tail_ms = 20
    cfg.llm.enabled = False

    gloss = Glossary(Path(tmp) / "g.jsonl")
    gloss.add("marbel.example", alias="merbil.example")
    gloss.add("Shutfim")

    prov = provider or FakeProvider(text)
    router = ProviderRouter({"fake": prov}, ["fake"], network=NetworkMonitor())
    injector = RecordingInjector()
    store = Store(Path(tmp) / "test.db")
    audio = FakeAudio()

    ctrl = Controller(
        cfg=cfg, audio=audio, router=router, injector=injector, glossary=gloss,
        pipeline_run=lambda t: pipeline.run(t, gloss, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=FakeForeground(app_exe),
    )
    return ctrl, injector, store, prov, audio


def run_dictation(ctrl, hold_s=0.15, timeout=6.0):
    ctrl.start()
    ctrl.queue.put_nowait(events.HotkeyDown())
    time.sleep(hold_s)
    ctrl.queue.put_nowait(events.HotkeyUp())
    deadline = time.time() + timeout
    while time.time() < deadline:
        if ctrl.phase in (Phase.IDLE, Phase.ERROR) and ctrl._session is None:
            time.sleep(0.15)
            if ctrl.phase in (Phase.IDLE, Phase.ERROR):
                break
        time.sleep(0.05)
    ctrl.stop()


with tempfile.TemporaryDirectory() as tmp:
    print("=== english dictation ===")
    ctrl, inj, store, prov, _ = build("send the invoice to merbil.example today", tmp)
    run_dictation(ctrl)
    check("one injection", len(inj.injected), 1)
    check("glossary alias applied", "marbel.example" in inj.injected[0], True)
    check("capitalised", inj.injected[0][0], "S")
    check("glossary terms reached the engine", "Shutfim" in prov.seen_terms, True)
    check("audio reached the engine", prov.audio_bytes > 0, True)
    rec = store.last_dictation()
    check("recorded in history", rec is not None and rec.app_exe, "notepad.exe")
    check("raw asr text kept", "merbil.example" in rec.asr_text, True)
    check("injected text stored", rec.injected_text, inj.injected[0])
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== hebrew with english term (the code-switching case) ===")
    ctrl, inj, store, _, _ = build("צריך לעשות deploy ל-Kubernetes מחר", tmp)
    run_dictation(ctrl)
    check("one injection", len(inj.injected), 1)
    out = inj.injected[0]
    check("english term preserved in latin script", "Kubernetes" in out, True)
    check("hebrew preserved", "צריך" in out, True)
    check("no RTL mark (hebrew already leads)", out.startswith("‏"), False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== hebrew line starting with an english word ===")
    ctrl, inj, store, _, _ = build("Kubernetes לא עובד אצלי", tmp)
    run_dictation(ctrl)
    check("RTL mark prepended", inj.injected[0].startswith("‏"), True)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== short tap is discarded ===")
    ctrl, inj, store, _, _ = build("should not appear", tmp)
    ctrl.cfg.hotkey.min_hold_ms = 500
    run_dictation(ctrl, hold_s=0.05, timeout=2.0)
    check("nothing injected", len(inj.injected), 0)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== shortcut abort (ctrl+shift+T must not dictate) ===")
    ctrl, inj, store, _, _ = build("should not appear", tmp)
    ctrl.start()
    ctrl.queue.put_nowait(events.HotkeyDown())
    time.sleep(0.05)
    ctrl.queue.put_nowait(events.Aborted(reason="shortcut"))
    time.sleep(0.05)
    ctrl.queue.put_nowait(events.HotkeyUp())
    time.sleep(0.4)
    ctrl.stop()
    check("nothing injected", len(inj.injected), 0)
    check("back to idle", ctrl.phase, Phase.IDLE)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== empty transcript ===")
    ctrl, inj, store, _, _ = build("   ", tmp)
    run_dictation(ctrl)
    check("nothing injected", len(inj.injected), 0)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== engine failure is reported, not silent ===")
    ctrl, inj, store, _, _ = build("", tmp, provider=FakeProvider(fail=True))
    run_dictation(ctrl)
    check("nothing injected", len(inj.injected), 0)
    check("error surfaced", ctrl.phase, Phase.ERROR)
    check("error message captured", "unavailable" in ctrl.last_error.lower(), True)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== latency stats ===")
    store = Store(Path(tmp) / "s.db")
    for ms in (400, 500, 600, 700, 2000):
        store.add_dictation(latency_total_ms=ms, app_exe="x.exe")
    stats = store.latency_percentiles(7)
    check("counts all rows", stats["n"], 5)
    check("p50", stats["p50"], 600.0)
    check("p90", stats["p90"], 2000.0)
    store.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all end-to-end checks OK")
