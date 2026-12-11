"""Raw Win32 calls must declare their types, and handles must survive 64-bit.

Two crashes with STATUS_HEAP_CORRUPTION (0xc0000374) traced back to
kernel32.OpenProcess being called with no restype: ctypes assumed a 32-bit int, truncating
the 64-bit HANDLE. That mangled value then went to QueryFullProcessImageNameW and
CloseHandle, which can close an unrelated handle and corrupt the process handle table.

This hammers the same path - resolving the foreground window, including protected
processes that force the raw fallback - many times over.
"""

import ctypes
import sys
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.context import foreground  # noqa: E402
from diktate.inject import win32  # noqa: E402
from diktate.ui import overlay as overlay_mod  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


print("=== prototypes are declared ===")
IS64 = ctypes.sizeof(ctypes.c_void_p) == 8
check("running 64-bit", IS64, True)
check("OpenProcess returns a HANDLE, not an int",
      foreground._k32.OpenProcess.restype, wintypes.HANDLE)
check("CloseHandle takes a HANDLE",
      foreground._k32.CloseHandle.argtypes, (wintypes.HANDLE,))
check("QueryFullProcessImageNameW declared",
      foreground._k32.QueryFullProcessImageNameW.restype, wintypes.BOOL)
check("SetForegroundWindow takes an HWND",
      foreground._u32.SetForegroundWindow.argtypes, (wintypes.HWND,))
check("window long uses pointer width",
      overlay_mod._GetWindowLongPtr.restype, ctypes.c_ssize_t)
check("SendInput declared", win32.user32.SendInput.restype, wintypes.UINT)
check("INPUT struct is the right size", ctypes.sizeof(win32.INPUT), 40 if IS64 else 28)

print("\n=== a HANDLE survives the round trip ===")
# Open our own process: the value must come back whole, not truncated to 32 bits.
h = foreground._k32.OpenProcess(0x1000, False, ctypes.windll.kernel32.GetCurrentProcessId())
check("got a handle", bool(h), True)
buf = ctypes.create_unicode_buffer(512)
size = wintypes.DWORD(512)
ok = foreground._k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
check("queried our own image name", bool(ok), True)
print(f"      -> {buf.value.rsplit(chr(92), 1)[-1]}")
check("closed cleanly", bool(foreground._k32.CloseHandle(h)), True)

print("\n=== hammering the foreground lookup ===")
# This is what runs before every injection, and where both crashes happened.
seen = set()
for _ in range(4000):
    t = foreground.current()
    seen.add(t.exe)
print(f"      4000 lookups, saw: {sorted(x for x in seen if x)[:6]}")
check("survived 4000 lookups", True, True)

print("\n=== every visible process, including protected ones ===")
# Protected/elevated PIDs force the raw ctypes fallback - the path that was broken.
import subprocess
out = subprocess.run(
    ["powershell", "-NoProfile", "-Command",
     "Get-Process | Select-Object -ExpandProperty Id"],
    capture_output=True, text=True, timeout=60,
)
pids = [int(x) for x in out.stdout.split() if x.strip().isdigit()]
resolved = 0
for pid in pids[:400]:
    if foreground._exe_for_pid(pid):
        resolved += 1
print(f"      resolved {resolved} of {min(len(pids), 400)} process names without crashing")
check("survived the protected-process path", resolved > 0, True)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("win32 type declarations OK")
