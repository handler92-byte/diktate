"""Confirm audio is streamed WHILE the key is held, not buffered until release.

The original implementation opened the connection on release and flushed everything at
once. That threw away the latency win and made Soniox - a realtime API - hang up. This
test pins the corrected behaviour.
"""

import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate import hotkey as hotkeymod  # noqa: E402

# These holds are simulated - no physical key is down - so the controller's lost-key-up
# failsafe (which asks the OS for the real key state) would end every hold after 150 ms.
# Pretend the keys are held for the duration of the test.
hotkeymod.combo_physically_down = lambda vk_groups: True
from diktate import events  # noqa: E402
from diktate.asr.base import AsrProvider, AsrSession, Health, TranscriptResult  # noqa: E402
from diktate.asr.router import NetworkMonitor, ProviderRouter  # noqa: E402
from diktate.learn.store import Store  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402
from diktate.state import Controller, Phase  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_e2e import FakeAudio, FakeForeground, NoLlm, RecordingInjector  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


def check_true(label, got, note=""):
    ok = bool(got)
    if not ok:
        failures.append(f"{label} {note}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r} {note}")


class SpyingSession(AsrSession):
    """Records when each chunk arrived, relative to the moment of key release."""

    def __init__(self, owner):
        self.owner = owner
        self.owner.opened_at = time.perf_counter()

    def feed(self, pcm: bytes) -> None:
        self.owner.feed_times.append(time.perf_counter())

    def finalize(self, timeout_s: float = 8.0) -> TranscriptResult:
        self.owner.finalized_at = time.perf_counter()
        return TranscriptResult(text="streamed hello", provider="spy", model="spy-1")

    def abort(self) -> None:
        pass


class SpyProvider(AsrProvider):
    name = "spy"
    supports_streaming = True
    requires_network = False

    def __init__(self):
        self.feed_times: list[float] = []
        self.opened_at = 0.0
        self.finalized_at = 0.0

    def available(self):
        return True, ""

    def health(self):
        return Health.OK

    def open(self, req):
        return SpyingSession(self)


class TrickleAudio(FakeAudio):
    """Emits frames steadily over time, the way a real microphone does."""

    def __init__(self):
        super().__init__(frames=0)
        self._stop = threading.Event()
        self._thread = None

    def arm(self, include_preroll=True):
        self.armed = True
        self._thread = threading.Thread(target=self._pump, daemon=True)
        self._thread.start()

    def _pump(self):
        while not self._stop.is_set():
            self.frames.put_nowait(b"\x00\x00" * 512)
            time.sleep(0.032)

    def disarm(self):
        self.armed = False
        self._stop.set()


with tempfile.TemporaryDirectory() as tmp:
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 100
    cfg.audio.tail_ms = 100
    cfg.llm.enabled = False

    gloss = Glossary(Path(tmp) / "g.jsonl")
    spy = SpyProvider()
    router = ProviderRouter({"spy": spy}, ["spy"], network=NetworkMonitor())
    injector = RecordingInjector()
    store = Store(Path(tmp) / "t.db")
    audio = TrickleAudio()

    ctrl = Controller(
        cfg=cfg, audio=audio, router=router, injector=injector, glossary=gloss,
        pipeline_run=lambda t: pipeline.run(t, gloss, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=FakeForeground(),
    )
    ctrl.start()

    HOLD = 1.0
    ctrl.queue.put_nowait(events.HotkeyDown())
    time.sleep(HOLD)
    released = time.perf_counter()
    ctrl.queue.put_nowait(events.HotkeyUp())

    deadline = time.time() + 6
    while time.time() < deadline and not injector.injected:
        time.sleep(0.05)
    ctrl.stop()

    print(f"held for {HOLD:.1f}s, {len(spy.feed_times)} chunks fed\n")

    check("text injected", injector.injected, ["Streamed hello"])
    check_true("connection opened before release",
               spy.opened_at < released,
               f"(opened {released - spy.opened_at:.2f}s before)")

    before = [t for t in spy.feed_times if t < released]
    after = [t for t in spy.feed_times if t >= released]
    print(f"      chunks during hold: {len(before)}, after release: {len(after)}")
    check_true("most audio was sent during the hold",
               len(before) > len(after), f"({len(before)} vs {len(after)})")
    check_true("audio actually streamed while holding", len(before) >= 10,
               f"({len(before)} chunks)")

    # Chunks should be spread across the hold, not bunched into one burst.
    if len(before) > 3:
        span = before[-1] - before[0]
        check_true("feeding was spread over time, not one burst",
                   span > HOLD * 0.5, f"(spanned {span:.2f}s of a {HOLD:.1f}s hold)")

    check_true("finalised promptly after release",
               spy.finalized_at - released < 0.6,
               f"({(spy.finalized_at - released) * 1000:.0f} ms)")

    rec = store.last_dictation()
    check_true("latency recorded from release, not from key-down",
               rec is not None and rec.latency_total_ms < 600,
               f"({rec.latency_total_ms if rec else '?'} ms)")
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a quick tap must not open a connection ===")
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 400
    cfg.llm.enabled = False
    gloss = Glossary(Path(tmp) / "g.jsonl")
    spy = SpyProvider()
    router = ProviderRouter({"spy": spy}, ["spy"], network=NetworkMonitor())
    injector = RecordingInjector()
    store = Store(Path(tmp) / "t.db")
    audio = TrickleAudio()

    ctrl = Controller(
        cfg=cfg, audio=audio, router=router, injector=injector, glossary=gloss,
        pipeline_run=lambda t: pipeline.run(t, gloss, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=FakeForeground(),
    )
    ctrl.start()
    ctrl.queue.put_nowait(events.HotkeyDown())
    time.sleep(0.08)
    ctrl.queue.put_nowait(events.HotkeyUp())
    time.sleep(0.8)
    ctrl.stop()

    check("nothing injected", injector.injected, [])
    check("no connection opened", spy.opened_at, 0.0)
    check("back to idle", ctrl.phase, Phase.IDLE)
    store.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("streaming behaviour OK")
