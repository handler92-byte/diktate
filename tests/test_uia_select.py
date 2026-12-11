"""The UI Automation helper must fail safely and keep Hebrew intact on the way back.

Runs the real PowerShell script, but only against a missing window and a hidden one of
its own, so nothing on screen is focused, selected or typed into.
"""

import base64
import subprocess
import sys
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.inject import uia  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


print("=== a window that does not exist ===")
r = uia.select_text(0x7FFFFFF0, "שלום world")
check("reports failure", r.ok, False)
check("with a reason", bool(r.reason), True)
print("      reason:", r.reason)

print("\n=== a real window with no text box holding our text ===")
root = tk.Tk()
root.withdraw()             # never shown: nothing on screen changes
tk.Label(root, text="nothing to see").pack()
root.update()
# UI Automation questions about a window are answered by that window's thread, so keep
# this one pumping while the helper asks.
import threading  # noqa: E402

box: dict = {}
hwnd = int(root.wm_frame(), 16)        # Tk may only be touched from this thread
worker = threading.Thread(target=lambda: box.update(
    r=uia.select_text(hwnd, "a sentence nobody typed 8f3a1c")))
worker.start()
while worker.is_alive():
    root.update()
    worker.join(0.02)
r = box["r"]
check("reports failure", r.ok, False)
check("without an error", r.reason.startswith("error"), False)
print("      reason:", r.reason)
root.destroy()

print("\n=== Hebrew survives the round trip through the console ===")
text = "בדיקה של עברית and English"
b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
ps = (
    "$raw = [Console]::In.ReadToEnd().Trim();"
    "$s = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($raw));"
    "[Console]::Out.WriteLine([Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($s)))"
)
out = subprocess.run(["powershell.exe", "-NoProfile", "-Command", ps], input=b64,
                     capture_output=True, text=True, creationflags=0x08000000).stdout.strip()
check("identical", base64.b64decode(out).decode("utf-8"), text)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("UI Automation helper OK")
