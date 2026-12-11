"""Microphone capture, isolated in its own process.

PortAudio is native code talking to a driver, and on this hardware the driver stalls.
Recovering from a stall inside the main process meant tearing PortAudio down and
rebuilding it around threads that were still wedged in the driver - and one of those
threads eventually touched freed memory and took the whole app down with an access
violation in libportaudio. No amount of care in-process makes that teardown safe.

So the stream lives here instead. The parent's recovery is to kill this process and start
another: the OS reclaims every thread and handle, wedged or not, and a crash in the audio
stack can only ever cost this helper. It is run by path with ``-P`` and imports nothing
from the package, so it starts in a fraction of a second.

Protocol on stdout: one JSON line (``{"ok": true, "pid": ..., "device": ...}`` or
``{"ok": false, "error": ...}``), then fixed-size records of one status byte (non-zero
means PortAudio reported an over/underrun) followed by one block of int16 PCM.
"""

import json
import os
import queue
import sys
import threading


def _exit_when_parent_goes() -> None:
    # The parent holds the other end of stdin open for as long as it wants audio. EOF
    # means it closed the pipe or died; either way nobody is listening. os._exit skips
    # PortAudio's teardown on purpose - that is the call that hangs on a wedged device.
    try:
        sys.stdin.buffer.read()
    except Exception:
        pass
    os._exit(0)


def main(argv: list[str]) -> None:
    rate, block, channels = int(argv[0]), int(argv[1]), int(argv[2])
    device = int(argv[3]) if len(argv) > 3 and argv[3] != "default" else None
    out = sys.stdout.buffer

    threading.Thread(target=_exit_when_parent_goes, daemon=True).start()

    # Above-normal, so the pipe keeps moving when the machine is busy. Set here rather
    # than by the parent: the venv's python.exe is a launcher, and Windows does not
    # hand this priority class down to the interpreter it starts.
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32")
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.SetPriorityClass.argtypes = (ctypes.c_void_p, ctypes.c_ulong)
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00008000)
    except Exception:
        pass

    blocks: queue.SimpleQueue = queue.SimpleQueue()

    def callback(indata, frames, time_info, status) -> None:
        # High-priority PortAudio thread: copy and hand off, nothing else.
        blocks.put((b"\x01" if status else b"\x00") + bytes(indata))

    try:
        import sounddevice as sd

        stream = sd.RawInputStream(
            samplerate=rate,
            blocksize=block,
            channels=channels,
            dtype="int16",
            device=device,
            latency="low",
            callback=callback,
        )
        stream.start()
        dev = sd.query_devices(device if device is not None else sd.default.device[0])
        header = {"ok": True, "pid": os.getpid(), "device": dev.get("name", "?")}
    except Exception as exc:
        out.write((json.dumps({"ok": False, "error": str(exc)}) + "\n").encode("utf-8"))
        out.flush()
        os._exit(1)

    try:
        out.write((json.dumps(header) + "\n").encode("utf-8"))
        out.flush()
        while True:
            out.write(blocks.get())
            out.flush()
    except Exception:
        pass                            # the parent closed the pipe
    os._exit(0)


if __name__ == "__main__":
    main(sys.argv[1:])
