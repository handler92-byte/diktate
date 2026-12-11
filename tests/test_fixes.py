"""Regression tests for the issues found during real use."""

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
from diktate.inject.injector import Injector, InjectorConfig  # noqa: E402
from diktate.learn.store import Store  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402
from diktate.state import Controller, Phase  # noqa: E402

from test_e2e import FakeAudio, FakeForeground, FakeProvider, NoLlm, RecordingInjector  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


# =========================================================================
print("=== vocabulary must survive a bad load (data-loss bug) ===")
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "g.jsonl"
    g = Glossary(path)
    g.add("Bituach Leumi")
    g.add("Shutfim")
    g.save()
    check("saved two terms", len(Glossary(path)), 2)

    # Simulate the failure: a fresh instance that loaded nothing, then shutting down.
    empty = Glossary(path)
    empty._terms.clear()
    empty.save()
    check("empty save refused, file intact", len(Glossary(path)), 2)

    check("not dirty after a plain load", Glossary(path).dirty, False)
    g2 = Glossary(path)
    g2.add("NewTerm")
    check("dirty after adding", g2.dirty, True)
    g2.save()
    check("clean after saving", g2.dirty, False)

    empty.save(force=True)
    check("force clears deliberately", len(Glossary(path)), 0)

# =========================================================================
print("\n=== space between consecutive dictations ===")
inj = Injector(InjectorConfig(space_between="auto", type_threshold=1000))
app = Target(exe="claude.exe", title="", hwnd=1, pid=1)
other = Target(exe="notepad.exe", title="", hwnd=2, pid=2)

check("first insertion has no leading space", inj._needs_leading_space("Hello there.", app), False)
inj._last = (time.perf_counter(), "claude.exe", ".")
check("second insertion in same app gets a space",
      inj._needs_leading_space("Next sentence.", app), True)
check("different app does not", inj._needs_leading_space("Next sentence.", other), False)

inj._last = (time.perf_counter(), "claude.exe", "\n")
check("no space after a newline", inj._needs_leading_space("Next.", app), False)

inj._last = (time.perf_counter() - 3600, "claude.exe", ".")
check("stale insertion does not count", inj._needs_leading_space("Next.", app), False)

inj._last = (time.perf_counter(), "claude.exe", ".")
check("text that already starts with a space is left alone",
      inj._needs_leading_space(" Next.", app), False)

never = Injector(InjectorConfig(space_between="never"))
never._last = (time.perf_counter(), "claude.exe", ".")
check("never mode", never._needs_leading_space("Next.", app), False)

always = Injector(InjectorConfig(space_between="always"))
check("always mode, even first time", always._needs_leading_space("Next.", app), True)

# =========================================================================
print("\n=== sentence spacing and capitalisation inside one transcript ===")
cfg = cfgmod.Config()
with tempfile.TemporaryDirectory() as tmp:
    gl = Glossary(Path(tmp) / "g.jsonl")
    cases = [
        ("It works.But there is no space.", "It works. But there is no space."),
        ("I think so. Um, do you agree?", "I think so. Do you agree?"),
        ("First point. Uh second point.", "First point. Second point."),
        ("Email me at marbel.example please", "Email me at marbel.example please"),
        ("The value is 3.14 exactly", "The value is 3.14 exactly"),
        ("Run test.py now", "Run test.py now"),
        ("He works at the U.S.A office", "He works at the U.S.A office"),
    ]
    for src, want in cases:
        got = pipeline.run(src, gl, cfg.post, cfg.inject).text
        check(f"{src[:34]!r}", got, want)

# =========================================================================
print("\n=== hands-free (double tap) ===")
with tempfile.TemporaryDirectory() as tmp:
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 50
    cfg.audio.tail_ms = 50
    cfg.llm.enabled = False
    gl = Glossary(Path(tmp) / "g.jsonl")
    prov = FakeProvider("hands free dictation works")
    router = ProviderRouter({"fake": prov}, ["fake"], network=NetworkMonitor())
    injector = RecordingInjector()
    store = Store(Path(tmp) / "t.db")
    audio = FakeAudio(frames=40)

    ctrl = Controller(
        cfg=cfg, audio=audio, router=router, injector=injector, glossary=gl,
        pipeline_run=lambda t: pipeline.run(t, gl, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=FakeForeground(),
    )
    ctrl.start()

    ctrl.queue.put_nowait(events.DoubleTap())      # start hands-free
    time.sleep(0.3)
    check("latched session is listening", ctrl.phase, Phase.LISTENING)
    check("session is marked latched", ctrl._session is not None and ctrl._session.latched, True)

    ctrl.queue.put_nowait(events.HotkeyUp())       # releasing must NOT stop it
    time.sleep(0.2)
    check("still listening after key release", ctrl.phase, Phase.LISTENING)

    ctrl.queue.put_nowait(events.Ignored(reason="synthetic key press"))
    time.sleep(0.2)
    check("still listening after an ignored key press", ctrl.phase, Phase.LISTENING)
    check("nothing injected yet", injector.injected, [])

    ctrl.queue.put_nowait(events.DoubleTap())      # tap again to stop
    deadline = time.time() + 5
    while time.time() < deadline and not injector.injected:
        time.sleep(0.05)
    ctrl.stop()

    check("injected after second tap", len(injector.injected), 1)
    check("text correct", injector.injected[0], "Hands free dictation works")
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a single press also stops hands-free ===")
    cfg = cfgmod.Config()
    cfg.hotkey.min_hold_ms = 50
    cfg.audio.tail_ms = 50
    cfg.llm.enabled = False
    gl = Glossary(Path(tmp) / "g.jsonl")
    router = ProviderRouter({"fake": FakeProvider("stopped by press")}, ["fake"],
                            network=NetworkMonitor())
    injector = RecordingInjector()
    store = Store(Path(tmp) / "t.db")
    ctrl = Controller(
        cfg=cfg, audio=FakeAudio(frames=40), router=router, injector=injector, glossary=gl,
        pipeline_run=lambda t: pipeline.run(t, gl, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=FakeForeground(),
    )
    ctrl.start()
    ctrl.queue.put_nowait(events.DoubleTap())
    time.sleep(0.3)
    ctrl.queue.put_nowait(events.HotkeyDown())
    deadline = time.time() + 5
    while time.time() < deadline and not injector.injected:
        time.sleep(0.05)
    ctrl.stop()
    check("stopped and injected", injector.injected, ["Stopped by press"])
    store.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all fix regressions OK")
