"""Interactive check that text really lands in real applications.

This one DOES type into whatever window you focus, so it is not part of the automated
suite. Run it, then click into the app you want to test.

    .venv\\Scripts\\python.exe tests\\manual_inject.py

The Hebrew and mixed-script cases are the ones that find bugs. Gmail and WhatsApp Web are
worth testing specifically: both decide paragraph direction from the first strong character,
so a Hebrew sentence opening with an English word is the interesting case.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.context import foreground  # noqa: E402
from diktate.inject import clipboard  # noqa: E402
from diktate.inject.injector import Injector, InjectorConfig  # noqa: E402

CASES = [
    ("english short", "Hello from Diktate."),
    ("english long", "This sentence is comfortably past the typing threshold, so it should "
                     "arrive via the clipboard instead of being typed character by character."),
    ("hebrew", "שלום, זאת בדיקה של עברית."),
    ("hebrew leading english", "Kubernetes לא עובד אצלי היום."),
    ("mixed", "צריך לעשות deploy ל-Kubernetes לפני שאני שולח את ה-PR."),
    ("punctuation and digits", "Invoice #4471 — due 15/09, total ₪1,250.50 (net 30)."),
    ("emoji (surrogate pairs)", "Shipped it 🚀 looks good 😀"),
    ("multiline", "First line.\nSecond line."),
]


def main() -> int:
    countdown = 6
    print(__doc__)
    print(f"Focus the target window within {countdown} seconds...\n")
    for i in range(countdown, 0, -1):
        print(f"  {i}...", end="\r", flush=True)
        time.sleep(1)

    target = foreground.current()
    print(f"\ntyping into: {target.exe or '?'} - {target.title[:50]!r}\n")

    sentinel = "CLIPBOARD-CANARY-שלום"
    clipboard.set_text(sentinel)

    injector = Injector(InjectorConfig())
    for label, text in CASES:
        strategy = injector.choose(text, target)
        print(f"  [{strategy.value:5s}] {label}")
        result = injector.inject(text, target)
        if not result.ok:
            print(f"          FAILED: {result.detail}")
        time.sleep(0.7)

    time.sleep(0.4)
    restored = clipboard.get_text()
    print()
    if restored == sentinel:
        print("PASS  clipboard was restored intact")
    else:
        print(f"FAIL  clipboard NOT restored: {restored!r}")
        return 1

    print("\nNow check the target window:")
    print("  - every line arrived, in the right order")
    print("  - Hebrew reads right-to-left with punctuation on the left")
    print("  - 'Kubernetes' and 'deploy' are still in Latin letters")
    print("  - the emoji rendered rather than appearing as boxes or garbage")
    return 0


if __name__ == "__main__":
    sys.exit(main())
