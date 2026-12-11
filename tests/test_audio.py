"""Audio capture smoke test: opens the mic, records briefly, checks the pre-roll ring."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.audio import capture  # noqa: E402
from diktate.audio.ring import PreRollBuffer  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


def check_true(label, got, note=""):
    ok = bool(got)
    if not ok:
        failures.append(f"{label}: {got!r} {note}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r} {note}")


# --- ring buffer maths ---------------------------------------------------------
ring = PreRollBuffer.for_duration(600, 16000, 512)
check("600ms at 16k/512 = 19 frames", ring._frames.maxlen, 19)
for i in range(50):
    ring.push(bytes(1024))
check("ring is bounded", len(ring), 19)
check("snapshot size", len(ring.snapshot()), 19 * 1024)
ring.clear()
check("clear empties", len(ring), 0)

# --- helpers -------------------------------------------------------------------
pcm = b"\x00\x00" * 16000
check("duration_ms of 1s", capture.duration_ms(pcm), 1000)
wav = capture.pcm_to_wav(pcm)
check("wav RIFF header", wav[:4], b"RIFF")
check("wav WAVE tag", wav[8:12], b"WAVE")
check("wav payload size", len(wav), 44 + len(pcm))
check("float conversion length", len(capture.pcm_to_float(pcm)), 16000)

# --- real devices --------------------------------------------------------------
devs = capture.list_input_devices()
print(f"\n      default input: {capture.default_input_name()}")
for idx, name, ch in devs[:6]:
    print(f"      [{idx}] {name} ({ch}ch)")
check_true("at least one input device", len(devs) > 0)

# --- live capture --------------------------------------------------------------
eng = capture.AudioEngine(preroll_ms=600)
eng.start()
try:
    time.sleep(0.8)  # let the pre-roll ring fill while idle
    preroll_frames = len(eng.preroll)
    check_true("preroll fills while idle", preroll_frames >= 15, f"({preroll_frames} frames)")

    eng.arm()
    time.sleep(1.0)
    eng.disarm()
    pcm = eng.drain()
finally:
    eng.stop()

ms = capture.duration_ms(pcm)
print(f"      captured {len(pcm)} bytes = {ms} ms (1000 ms live + ~600 ms preroll)")
check_true("captured roughly 1.6s", 1300 <= ms <= 1900, f"({ms} ms)")
check_true("no xruns", eng.xruns == 0, f"({eng.xruns} xruns)")

arr = capture.pcm_to_float(pcm)
peak = float(abs(arr).max()) if arr.size else 0.0
print(f"      peak level: {peak:.4f} (non-zero means the mic is live)")
check_true("audio buffer is well-formed", arr.size == len(pcm) // 2)

# --- the capture helper is disposable ------------------------------------------
import ctypes  # noqa: E402
import os  # noqa: E402
import signal  # noqa: E402


def pid_alive(pid: int) -> bool:
    k32 = ctypes.WinDLL("kernel32")
    handle = k32.OpenProcess(0x1000, False, pid)        # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    code = ctypes.c_ulong()
    k32.GetExitCodeProcess(handle, ctypes.byref(code))
    k32.CloseHandle(handle)
    return code.value == 259                            # STILL_ACTIVE


print("\n=== a crash in the audio stack costs only the helper ===")
eng = capture.AudioEngine(preroll_ms=600)
eng.start()
try:
    time.sleep(0.5)
    first = eng._stream
    first_pid = getattr(first, "helper_pid", None)
    check_true("helper reported its own pid", isinstance(first_pid, int), f"({first_pid})")
    check_true("and it is not this process", first_pid != os.getpid())

    os.kill(first_pid, signal.SIGTERM)                  # the audio stack "crashes"
    time.sleep(1.0)
    check("a dead helper is noticed", eng.alive, False)

    eng.ensure_alive()
    time.sleep(1.0)
    check_true("and replaced by a working one", eng.alive and eng._stream is not first)
    second_pid = getattr(eng._stream, "helper_pid", None)

    eng.arm(include_preroll=False)
    time.sleep(0.5)
    eng.disarm()
    ms = capture.duration_ms(eng.drain())
    check_true("audio flows from the replacement", 300 <= ms <= 700, f"({ms} ms)")
finally:
    eng.stop()
time.sleep(0.5)
check("stop leaves no helper behind", pid_alive(second_pid), False)

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all audio checks OK")
