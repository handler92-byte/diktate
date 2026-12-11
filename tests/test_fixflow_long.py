"""Ctrl+Shift+Z for long dictations, and pressing it twice.

Found 29.11.2026, reading every correction since 17.11 that ended on the clipboard:

* Five were dictations of 460-720 characters. Replacing in place was refused outright past
  300, so those could only ever be pasted by hand. Long text is now selected a word at a
  time and corrected to the exact character, against a simulated text box here.
* One opened a second dialog: the hotkey pressed again while the first was up. The new
  dialog discarded the edit in progress, and with Diktate's own window in front it could
  no longer replace anything.
"""

import os
import string
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate import state as state_mod  # noqa: E402
from diktate.asr.router import NetworkMonitor, ProviderRouter  # noqa: E402
from diktate.context.foreground import Target  # noqa: E402
from diktate.inject import clipboard, typer  # noqa: E402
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


class Editor:
    """A text box: the caret sits after what we typed; selections are anchored there."""

    def __init__(self, before, typed, word_mode="space"):
        self.text = before + typed
        self.anchor = self.focus = len(self.text)
        self.word_mode = word_mode
        self.clip = ""
        self.seq = 0
        self.keys = 0

    def _word_left(self, i):
        t = self.text
        while i > 0 and t[i - 1].isspace():
            i -= 1
        if self.word_mode == "punct" and i > 0 and t[i - 1] in string.punctuation:
            return i - 1                       # punctuation is a stop of its own
        while i > 0 and not t[i - 1].isspace() and not (
            self.word_mode == "punct" and t[i - 1] in string.punctuation
        ):
            i -= 1
        return i

    def select_left(self, n):
        self.keys += n
        self.focus = max(0, self.focus - n)

    def select_right(self, n):
        self.keys += n
        self.focus = min(self.anchor, self.focus + n)

    def select_words_left(self, n):
        self.keys += n
        for _ in range(n):
            self.focus = self._word_left(self.focus)

    def collapse(self):
        self.focus = self.anchor

    def copy(self, *_a):
        self.clip = self.text[self.focus:self.anchor]
        self.seq += 1

    def type_over(self, s):
        self.text = self.text[:self.focus] + s + self.text[self.anchor:]
        self.anchor = self.focus = self.focus + len(s)


class Shell:
    def __init__(self, exe="claude.exe", pid=1):
        self.exe, self.pid = exe, pid

    def current(self):
        return Target(exe=self.exe, title="", hwnd=77, pid=self.pid)

    def focus_window(self, hwnd, timeout_ms=900):
        return True

    def is_elevated_target(self, t):
        return False


class Injector:
    def __init__(self, ed):
        self.ed = ed

    def inject(self, text, target=None):
        self.ed.type_over(text)
        return InjectResult(ok=True, strategy=Strategy.PASTE, text=text)


def build(tmp, ed, typed, shell=None):
    cfg = cfgmod.Config()
    cfg.llm.enabled = False
    gl = Glossary(Path(tmp) / "g.jsonl")
    store = Store(Path(tmp) / "t.db")
    router = ProviderRouter({"fake": FakeProvider("x")}, ["fake"], network=NetworkMonitor())
    ctrl = Controller(
        cfg=cfg, audio=FakeAudio(), router=router, injector=Injector(ed), glossary=gl,
        pipeline_run=lambda t: pipeline.run(t, gl, cfg.post, cfg.inject),
        llm=NoLlm(), store=store, foreground=shell or Shell(),
    )
    ctrl._last_typed, ctrl._last_hwnd = typed, 77
    typer.select_left = ed.select_left
    typer.select_right = ed.select_right
    typer.select_words_left = ed.select_words_left
    typer.collapse_selection = ed.collapse
    clipboard.save = lambda: {}
    clipboard.get_text = lambda: ed.clip
    clipboard.set_text = lambda t: setattr(ed, "handed_over", t)
    clipboard.restore = lambda s: None
    state_mod.win32.chord = ed.copy
    state_mod.win32.clipboard_sequence = lambda: ed.seq
    state_mod.win32.drain_modifiers = lambda *a, **k: True
    return ctrl, store


LONG = (" So the plan for Tuesday is this: first we call the Bituach Leumi office, "
        "then we send Rachel the summary (with the medical committee dates), and "
        "after that - assuming nobody objects - we file the appeal. I'd rather not "
        "wait another week, because the deadline is close and the family has already "
        "waited long enough. Please also check whether the school's report, the one "
        "from October, says anything about the hours of support he gets in class.")
FIXED = LONG.strip().replace("Tuesday", "Wednesday")
BEFORE = "Earlier text in the box that must survive. "

for mode in ("space", "punct"):
    with tempfile.TemporaryDirectory() as tmp:
        print(f"\n=== {len(LONG)} chars, word stops at {'spaces' if mode == 'space' else 'punctuation too'} ===")
        ed = Editor(BEFORE, LONG, mode)
        ctrl, store = build(tmp, ed, LONG)
        ctrl._replace_last(FIXED)
        check("replaced in place", ed.text, BEFORE + FIXED)
        check("nothing handed to the clipboard", hasattr(ed, "handed_over"), False)
        check("far fewer keystrokes than characters", ed.keys < len(LONG) // 2, True)
        print(f"      {ed.keys} keystrokes for {len(LONG)} characters")
        store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a long dictation with nothing in front of it ===")
    ed = Editor("", LONG.strip())
    ctrl, store = build(tmp, ed, LONG.strip())
    ctrl._replace_last(FIXED)
    check("replaced", ed.text, FIXED)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a long dictation the user has since edited is left alone ===")
    ed = Editor(BEFORE, LONG)
    ed.text = ed.text.replace("appeal", "objection")
    ed.anchor = ed.focus = len(ed.text)
    snapshot = ed.text
    ctrl, store = build(tmp, ed, LONG)
    ctrl._replace_last(FIXED)
    check("text untouched", ed.text, snapshot)
    check("correction offered on the clipboard", getattr(ed, "handed_over", None), FIXED)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== Windows line endings in the copy ===")
    typed = " First paragraph of the note.\nSecond paragraph, " + "with more words " * 20 + "end."
    ed = Editor(BEFORE, typed)
    real_copy = ed.copy

    def crlf_copy(*a):
        real_copy()
        ed.clip = ed.clip.replace("\n", "\r\n")
    ctrl, store = build(tmp, ed, typed)
    state_mod.win32.chord = crlf_copy
    ctrl._replace_last("Fixed.")
    check("replaced", ed.text, BEFORE + "Fixed.")
    store.close()


class Dialog:
    def __init__(self, open_=False):
        self.is_open = open_
        self.shown = []
        self.raised = 0

    def show(self, original, on_submit, can_replace=False, subtitle=""):
        self.shown.append(can_replace)
        self.is_open = True

    def raise_(self):
        self.raised += 1


def with_dictation(tmp, shell):
    ed = Editor("", "Hello wrold.")
    ctrl, store = build(tmp, ed, "Hello wrold.", shell=shell)
    store.add_dictation(
        app_exe="claude.exe", app_title="", provider="soniox", model="m",
        asr_text="Hello wrold.", formatted_text="Hello wrold.", injected_text="Hello wrold.",
        detected_lang="en", hebrew_ratio=0.0, confidence=1.0, audio_ms=1000,
        latency_asr_ms=1, latency_llm_ms=0, latency_total_ms=1,
        inject_strategy="paste", inject_ok=1,
    )
    return ctrl, store


with tempfile.TemporaryDirectory() as tmp:
    print("\n=== Ctrl+Shift+Z pressed again while the dialog is up ===")
    ctrl, store = with_dictation(tmp, Shell())
    dlg = Dialog()
    ctrl.fix_dialog = dlg
    ctrl._on_fix()
    ctrl._on_fix()
    check("one dialog, able to replace", dlg.shown, [True])
    check("the second press brings it forward", dlg.raised, 1)
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== Diktate's own window in front ===")
    ctrl, store = with_dictation(tmp, Shell(exe="pythonw.exe", pid=os.getpid()))
    dlg = Dialog()
    ctrl.fix_dialog = dlg
    ctrl._on_fix()
    check("can still replace", dlg.shown, [True])
    store.close()

with tempfile.TemporaryDirectory() as tmp:
    print("\n=== a different app in front ===")
    ctrl, store = with_dictation(tmp, Shell(exe="notepad.exe", pid=4242))
    dlg = Dialog()
    ctrl.fix_dialog = dlg
    ctrl._on_fix()
    check("clipboard only", dlg.shown, [False])
    store.close()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("long-text correction OK")
