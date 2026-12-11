"""An image on the clipboard must be left completely alone.

History: this originally asserted the opposite - that an image could be saved and put back
so long transcripts kept using the paste path. That optimisation caused three
process-killing heap corruptions (0xc0000374), which faulthandler pinned to
SetClipboardData inside restore(). EmptyClipboard frees the previous owner's memory, so
handing that buffer back afterwards is unsafe.

The rule now: if the clipboard holds anything we cannot faithfully reproduce, do not touch
it at all - type the text instead.
"""

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

import win32clipboard as wc  # noqa: E402
import win32con  # noqa: E402
from PIL import Image  # noqa: E402

from diktate.context.foreground import Target  # noqa: E402
from diktate.inject import clipboard  # noqa: E402
from diktate.inject.injector import Injector, InjectorConfig, Strategy  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


def put_image_on_clipboard() -> bytes:
    img = Image.new("RGB", (32, 24), (200, 40, 90))
    buf = io.BytesIO()
    img.save(buf, "BMP")
    dib = buf.getvalue()[14:]        # a DIB is a BMP without its 14-byte file header
    for _ in range(10):
        try:
            wc.OpenClipboard()
            break
        except Exception:
            pass
    try:
        wc.EmptyClipboard()
        wc.SetClipboardData(win32con.CF_DIB, dib)
    finally:
        wc.CloseClipboard()
    return dib


print("=== an image on the clipboard ===")
original = put_image_on_clipboard()
print(f"      placed a {len(original)}-byte image")

check("image detected", clipboard.holds_image(), True)
check("image blocks pasting", clipboard.holds_unrestorable(), True)

target = Target(exe="claude.exe", title="", hwnd=1, pid=1, win_class="Chrome_WidgetWin_1")
inj = Injector(InjectorConfig(type_threshold=25))
check("long text types rather than pasting", inj.choose("x" * 200, target), Strategy.TYPE)
check("short text still types", inj.choose("hi", target), Strategy.TYPE)

print("\n=== save() must not capture binary formats ===")
saved = clipboard.save()
check("no image captured", win32con.CF_DIB in saved, False)
check("nothing captured at all here", saved, {})

print("\n=== the image survives, because nothing touched it ===")
restored = None
for _ in range(10):
    try:
        wc.OpenClipboard()
        if wc.IsClipboardFormatAvailable(win32con.CF_DIB):
            restored = wc.GetClipboardData(win32con.CF_DIB)
        wc.CloseClipboard()
        break
    except Exception:
        try:
            wc.CloseClipboard()
        except Exception:
            pass
check("image still on the clipboard", restored is not None, True)
check("image byte-identical", bytes(restored or b"") == original, True)

print("\n=== plain text still round-trips ===")
clipboard.set_text("USER TEXT")
check("no longer blocks pasting", clipboard.holds_unrestorable(), False)
saved = clipboard.save()
check("text captured", saved.get(win32con.CF_UNICODETEXT), "USER TEXT")
clipboard.set_text("TRANSCRIPT")
clipboard.restore(saved)
check("text restored", clipboard.get_text(), "USER TEXT")

check("long text pastes when only text is present",
      inj.choose("x" * 200, target), Strategy.PASTE)

clipboard.set_text("")
print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("clipboard image handling OK")
