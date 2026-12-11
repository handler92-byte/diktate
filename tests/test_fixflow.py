"""Regression tests for the Ctrl+Shift+Z correction flow.

Reported failures, in the order they were found:
  * the corrected text often did not arrive, the text already in the box was sometimes
    erased, and sometimes an older clipboard entry was pasted - all because the edit
    dialog holds keyboard focus and the old code typed without restoring it;
  * later, the replacement "just did nothing" - the copy used to verify the selection
    fired before a busy renderer had processed 67 select keystrokes, so the clipboard
    never changed and the whole operation was abandoned.
"""

import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate import state as state_mod  # noqa: E402
from diktate.asr.router import NetworkMonitor, ProviderRouter  # noqa: E402
from diktate.context.foreground import Target  # noqa: E402
from diktate.inject import clipboard, typer, uia  # noqa: E402
from diktate.inject.injector import InjectResult, Strategy  # noqa: E402
from diktate.learn.store import Store  # noqa: E402
from diktate.post import pipeline  # noqa: E402
from diktate.post.glossary import Glossary  # noqa: E402
from diktate.state import Controller  # noqa: E402

from test_e2e import FakeAudio, FakeProvider, NoLlm  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


class Recorder:
    """Stands in for the Win32 layer, logging the exact sequence of operations."""

    def __init__(self, selection_returns, focus_ok=True, copies_before_success=1):
        self.ops: list[str] = []
        self.injected: list[str] = []
        self.selection_returns = selection_returns
        self.focus_ok = focus_ok
        self.copies_before_success = copies_before_success
        self.copies = 0
        self.sequence = 0

    def current(self):
        return Target(exe="claude.exe", title="", hwnd=77, pid=1)

    def focus_window(self, hwnd, timeout_ms=900):
        self.ops.append(f"focus({hwnd})")
        return self.focus_ok

    def is_elevated_target(self, t):
        return False

    def inject(self, text, target=None):
        self.ops.append(f"inject({text!r})")
        self.injected.append(text)
        return InjectResult(ok=True, strategy=Strategy.TYPE, text=text)

    # -- win32 stand-ins --------------------------------------------------
    def copy(self, mods, vk):
        self.copies += 1
        self.ops.append("copy" if self.copies_before_success == 1 else f"copy{self.copies}")
        if self.copies >= self.copies_before_success:
            self.sequence += 1          # Windows bumps this on every clipboard write


def wire(rec: Recorder, saved: dict | None = None):
    """Point the module-level primitives at the recorder."""
    typer.select_left = lambda n: rec.ops.append(f"select_left({n})")
    typer.collapse_selection = lambda: rec.ops.append("collapse")
    clipboard.save = lambda: (saved if saved is not None else {})
    clipboard.get_text = lambda: rec.selection_returns
    clipboard.set_text = lambda t: rec.ops.append(f"set_clipboard({t!r})")
    clipboard.restore = lambda s: rec.ops.append("restore_clipboard")
    state_mod.win32.chord = rec.copy
    state_mod.win32.clipboard_sequence = lambda: rec.sequence
    state_mod.win32.drain_modifiers = lambda *a, **k: True
    # Never the real thing in tests: it would ask UI Automation about a live window.
    uia.select_text = lambda hwnd, text: (
        rec.ops.append("uia"), uia.UiaSelection(False, reason="stubbed: not found"))[1]


def build(tmp, selection_returns, focus_ok=True, typed="Hello wrold.",
          copies_before_success=1, saved=None):
    cfg = cfgmod.Config()
    cfg.llm.enabled = False
    gl = Glossary(Path(tmp) / "g.jsonl")
    store = Store(Path(tmp) / "t.db")
    rec = Recorder(selection_returns, focus_ok, copies_before_success)
    router = ProviderRouter({"fake": FakeProvider("x")}, ["fake"], network=NetworkMonitor())

    ctrl = Controller(
        cfg=cfg, audio=FakeAudio(), router=router, injector=rec, glossary=gl,
        pipeline_run=lambda t: pipeline.run(t, gl, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=rec,
    )
    ctrl._last_typed = typed
    ctrl._last_hwnd = 77
    wire(rec, saved)
    return ctrl, rec, store


with tempfile.TemporaryDirectory() as tmp:
    print("=== happy path: selection matches, text is replaced ===")
    ctrl, rec, store = build(tmp, "Hello wrold.", saved={1: "USER CLIPBOARD"})
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("focus restored first", rec.ops[0], "focus(77)")
    check("selected exactly what was typed", rec.ops[1], "select_left(12)")
    check("copied before deleting", "copy" in rec.ops, True)
    check("replacement injected", rec.injected, ["Hello world."])
    check("clipboard restored", rec.ops[-1], "restore_clipboard")
    check("nothing was blind-deleted", any("backspace" in o for o in rec.ops), False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== caret moved: must NOT destroy the user's text ===")
    ctrl, rec, store = build(tmp, "something else entirely", saved={1: "USER CLIPBOARD"})
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("nothing injected", rec.injected, [])
    check("selection collapsed, text intact", "collapse" in rec.ops, True)
    check("correction offered via clipboard",
          any("set_clipboard('Hello world.')" in o for o in rec.ops), True)
    check("clipboard NOT restored over the correction",
          "restore_clipboard" in rec.ops, False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== focus cannot be restored: abort safely ===")
    ctrl, rec, store = build(tmp, "Hello wrold.", focus_ok=False)
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("no selection attempted", any("select_left" in o for o in rec.ops), False)
    check("nothing injected", rec.injected, [])
    check("correction offered via clipboard",
          any("set_clipboard" in o for o in rec.ops), True)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== selection length accounts for the separating space ===")
    # The injector prepends a space when continuing a previous dictation, so the stored
    # transcript is one character shorter than what actually reached the window.
    ctrl, rec, store = build(tmp, " Second sentence.", typed=" Second sentence.")
    ctrl._replace_last("Second sentence!")
    check("selected 17 chars including the leading space", rec.ops[1], "select_left(17)")
    check("replaced", rec.injected, ["Second sentence!"])
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== copy that lands late is retried, not abandoned ===")
    ctrl, rec, store = build(tmp, "Hello wrold.", copies_before_success=2)
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("copy was retried", rec.copies >= 2, True)
    check("replacement still succeeded", rec.injected, ["Hello world."])
    check("text was not abandoned", any("set_clipboard" in o for o in rec.ops), False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== the text box gets focus back late: select again, do not give up ===")
    # Found 21.11.2026: the app window was in front but its text box had not yet taken
    # the caret back, so the select keystrokes went nowhere and the copy stayed empty
    # however often it was repeated. Selecting again a moment later works.
    ctrl, rec, store = build(tmp, "Hello wrold.", copies_before_success=4)
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("selected twice", sum(o.startswith("select_left") for o in rec.ops), 2)
    check("any partial selection was dropped in between",
          rec.ops.index("collapse") < len(rec.ops) - 1 - rec.ops[::-1].index("select_left(12)"), True)
    check("replacement succeeded on the second round", rec.injected, ["Hello world."])
    check("text was not handed to the clipboard", any("set_clipboard" in o for o in rec.ops), False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== copy never registers: give up safely after retries ===")
    ctrl, rec, store = build(tmp, "Hello wrold.", copies_before_success=99)
    ctrl._replace_last("Hello world.")
    check("gave up after two rounds of 3 attempts", rec.copies, 6)
    check("nothing injected", rec.injected, [])
    check("selection collapsed", "collapse" in rec.ops, True)
    check("correction offered via clipboard",
          any("set_clipboard" in o for o in rec.ops), True)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== keys select nothing, UI Automation finds the text (2.12.2026) ===")
    ctrl, rec, store = build(tmp, "", copies_before_success=99)
    uia.select_text = lambda hwnd, text: (
        rec.ops.append(f"uia({hwnd})"),
        uia.UiaSelection(True, selected=text, focus_before="ControlType.Pane ''"))[1]
    ctrl._replace_last("Hello world.")
    print("      ops:", rec.ops)
    check("asked UI Automation about the right window", "uia(77)" in rec.ops, True)
    check("only after both keystroke rounds", rec.copies, 6)
    check("replacement succeeded", rec.injected, ["Hello world."])
    check("nothing handed to the clipboard", any("set_clipboard" in o for o in rec.ops), False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== UI Automation selects something else: still nothing destroyed ===")
    ctrl, rec, store = build(tmp, "", copies_before_success=99)
    uia.select_text = lambda hwnd, text: uia.UiaSelection(True, selected="some other text")
    ctrl._replace_last("Hello world.")
    check("nothing injected", rec.injected, [])
    check("correction offered via clipboard", any("set_clipboard" in o for o in rec.ops), True)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a selection that came back wrong is not second-guessed ===")
    ctrl, rec, store = build(tmp, "something else entirely")
    ctrl._replace_last("Hello world.")
    check("UI Automation not consulted", "uia" in rec.ops, False)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== replacement runs off the UI thread ===")
    ctrl, rec, store = build(tmp, "Hello wrold.")
    typer.select_left = lambda n: (time.sleep(0.3), rec.ops.append("slow_select"))[1]

    class Rec:
        id = 1
        asr_text = "Hello wrold."
        injected_text = "Hello wrold."

    t0 = time.perf_counter()
    ctrl._apply_fix(Rec(), "Hello world.", replace=True)
    elapsed = time.perf_counter() - t0
    check("submit returns immediately", elapsed < 0.15, True)
    time.sleep(1.2)
    check("work completed on the worker thread", rec.injected, ["Hello world."])
    store.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("correction flow OK")
