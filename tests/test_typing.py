"""End-to-end check that synthetic typing delivers every character.

Types into a small window this test owns, then reads back what arrived. Nothing is sent to
the user's applications.

Motivated by a real failure: "Yes, run it now." arrived as "Yes,runitnow." - the log showed
16 characters going in, so the spaces were lost between SendInput and the target window.
"""

import sys
import threading
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.inject import typer  # noqa: E402

CASES = [
    ("spaces between words", "Yes, run it now."),
    ("single space", "a b"),
    ("multiple words", "one two three four"),
    ("hebrew with spaces", "שלום עולם יקר"),
    ("mixed scripts", "צריך deploy עכשיו"),
    ("tab character", "a\tb"),
    ("punctuation and digits", "Invoice #4471 - due 15/09."),
]

failures = []
results: list[tuple[str, str, str]] = []


def run_case(root: tk.Tk, entry: tk.Text, label: str, text: str) -> None:
    entry.delete("1.0", "end")
    entry.focus_force()
    root.update()
    time.sleep(0.25)

    typer.type_text(text)

    deadline = time.time() + 2.0
    got = ""
    while time.time() < deadline:
        root.update()
        got = entry.get("1.0", "end-1c")
        if len(got) >= len(text):
            break
        time.sleep(0.05)
    time.sleep(0.15)
    root.update()
    got = entry.get("1.0", "end-1c")
    results.append((label, text, got))


root = tk.Tk()
root.title("Diktate typing test")
root.geometry("520x150+180+180")
entry = tk.Text(root, height=5, width=60, font=("Segoe UI", 11))
entry.pack(fill="both", expand=True, padx=8, pady=8)
root.update()
root.lift()
root.attributes("-topmost", True)
root.focus_force()
root.update()
time.sleep(0.8)

try:
    # Warm-up. A freshly created window is not always ready to receive synthetic input on
    # the first attempt, which made the first real case fail intermittently.
    for _ in range(3):
        entry.delete("1.0", "end")
        entry.focus_force()
        root.update()
        time.sleep(0.3)
        typer.type_text("warmup")
        time.sleep(0.3)
        root.update()
        if entry.get("1.0", "end-1c") == "warmup":
            break
    entry.delete("1.0", "end")
    root.update()

    for label, text in CASES:
        run_case(root, entry, label, text)
finally:
    root.destroy()

print(f"{'case':26s} {'ok':4s} sent -> received")
print("-" * 86)
for label, sent, got in results:
    ok = sent == got
    if not ok:
        failures.append(f"{label}: sent {sent!r}, got {got!r}")
    print(f"{label:26s} {'PASS' if ok else 'FAIL'} {sent!r}")
    if not ok:
        print(f"{'':26s}      -> {got!r}")
        lost = len(sent) - len(got)
        if lost:
            print(f"{'':26s}      {lost} character(s) lost")

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("typing delivers every character")
