"""Sanity checks for script detection and RTL handling.

Run: .venv\\Scripts\\python.exe tests\\test_text.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.util import text as t  # noqa: E402

SHALOM = "שלום"
MIXED = "צריך deploy ל-Kubernetes"
LATIN_FIRST = "Kubernetes לא עובד"
NIQQUD = "שָׁלוֹם"

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


check("RLM is U+200F", ord(t.RLM), 0x200F)
check("hebrew_ratio(hebrew)", t.hebrew_ratio(SHALOM), 1.0)
check("hebrew_ratio(latin)", t.hebrew_ratio("hello"), 0.0)
check("dominant(hebrew)", t.dominant_script(SHALOM), "he")
check("dominant(latin)", t.dominant_script("hello there"), "en")
check("starts_with_latin", t.starts_with_latin(LATIN_FIRST), True)
check("starts_with_latin(he)", t.starts_with_latin(SHALOM), False)

# A mostly-Hebrew line opening with a Latin word must gain the RLM prefix.
marked = t.apply_rtl_mark(LATIN_FIRST)
check("rtl_mark prepends RLM", marked[0], t.RLM)
check("rtl_mark idempotent-ish", t.apply_rtl_mark(marked)[0], t.RLM)
check("rtl_mark never mode", t.apply_rtl_mark(LATIN_FIRST, "never"), LATIN_FIRST)
check("rtl_mark skips pure english", t.apply_rtl_mark("hello world"), "hello world")

check("niqqud stripped", t.normalize_for_compare(NIQQUD), SHALOM)
check("bidi marks stripped", t.normalize_for_compare(t.RLM + "abc"), "abc")
check("case folded ascii only", t.normalize_for_compare("HeLLo"), "hello")
check("tokenize mixed", t.tokenize("hi עולם 12"), ["hi", "עולם", "12"])
check("scripts_differ", t.scripts_differ("Kubernetes", "קוברנטיס"), True)
check("mixed is mixed", t.dominant_script(MIXED), "mixed")

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all text helpers OK")
