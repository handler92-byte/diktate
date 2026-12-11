"""The correction dialog must be able to hand its text back.

Reported failure: Ctrl+A followed by Ctrl+C copied nothing, so the clipboard kept its
previous contents and the next paste inserted text from an unrelated session. Tk's text
widget binds Ctrl+A to "move to start of line", not select-all, and Ctrl+C copies only an
existing selection - so both keys were no-ops.
"""

import sys
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.ui.fixdialog import FixDialog  # noqa: E402

SAMPLE = "Yes, and also note that I've been working on a program with שלום mixed in."

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


root = tk.Tk()
root.withdraw()
pending = []
dialog = FixDialog(root, lambda fn: pending.append(fn))

submitted = []
dialog.show(SAMPLE, lambda text, replace: submitted.append((text, replace)),
            can_replace=True, subtitle="test")

check("show() queued work instead of touching Tk directly", len(pending), 1)
pending[0]()
root.update()

entry = dialog._entry
check("dialog holds the text", entry.get("1.0", "end-1c"), SAMPLE)

print("\n=== select all ===")
dialog._select_all()
root.update()
selected = entry.get("sel.first", "sel.last")
check("Ctrl+A selects everything", selected, SAMPLE)

print("\n=== copy with a selection ===")
root.clipboard_clear()
root.clipboard_append("STALE TEXT FROM AN EARLIER SESSION")
root.update()
dialog._copy()
root.update()
time.sleep(0.15)
check("clipboard now holds the correction", root.clipboard_get(), SAMPLE)

print("\n=== copy with nothing selected ===")
entry.tag_remove("sel", "1.0", "end")
root.clipboard_clear()
root.clipboard_append("STALE AGAIN")
root.update()
dialog._copy()
root.update()
time.sleep(0.15)
check("copies the whole box rather than nothing", root.clipboard_get(), SAMPLE)

print("\n=== bindings are actually attached ===")
for seq in ("<Control-a>", "<Control-c>"):
    check(f"{seq} bound on the text widget", bool(entry.bind(seq)), True)

check("select_all stops Tk's default handler", dialog._select_all(), "break")
check("copy stops Tk's default handler", dialog._copy(), "break")

dialog._cancel()
root.update()
root.destroy()

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("correction dialog copy behaviour OK")
