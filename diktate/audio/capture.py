"""Microphone capture.

16 kHz mono int16 throughout - the native input format of every provider we use, so there
is no resampling anywhere in the hot path. blocksize is 512 samples, which is exactly one
Silero VAD frame at 16 kHz (Silero requires *exactly* 512, not "at least"), so one audio
block maps to one VAD frame with no repacking.

The stream itself runs in a helper process (see ``helper.py`` for why); this module owns
that process, reads its blocks off a pipe, and never loads PortAudio itself. sounddevice
is imported only by the device-listing helpers at the bottom, which the daemon never
calls.
"""

from __future__ import annotations

import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import numpy as np

from .ring import PreRollBuffer
from ..util import logging as log

_log = log.get("audio")

_HELPER = Path(__file__).with_name("helper.py")
_CREATE_NO_WINDOW = 0x08000000

# A helper that has not reported its device yet is still starting, not dead. On a
# thrashing machine interpreter startup alone can take longer than the silence limit,
# and reviving on that basis would kill every helper before it ever opened the mic.
_STARTUP_PATIENCE_S = 30.0


def _console_python() -> str:
    """python.exe beside the running interpreter.

    The daemon runs under pythonw, which has no usable stdio; the helper needs real
    pipes, so it runs under the console interpreter with its window suppressed.
    """
    exe = Path(sys.executable)
    console = exe.with_name("python.exe")
    return str(console if console.exists() else exe)


class AudioEngine:
    """Owns the capture process, the pre-roll ring, and the live frame queue."""

    def __init__(
        self,
        sample_rate: int = 16000,
        blocksize: int = 512,
        channels: int = 1,
        device: int | None = None,
        preroll_ms: int = 600,
    ):
        self.sample_rate = sample_rate
        self.blocksize = blocksize
        self.channels = channels
        self.device = device
        self.preroll = PreRollBuffer.for_duration(preroll_ms, sample_rate, blocksize)

        self._stream: subprocess.Popen | None = None    # the capture helper
        self._wanted = False                # start() was called and stop() was not
        self._revive_lock = threading.Lock()
        self._opened = threading.Event()    # the current helper reported its device
        self._opened.set()
        self._open_error = ""
        self._spawned_at = 0.0
        self._armed = threading.Event()
        self._last_frame = 0.0          # monotonic time of the last audio block
        self._last_revive = 0.0
        self._futile_revives = 0        # revivals since the last real audio frame
        self.frames: queue.Queue[bytes] = queue.Queue()
        self._level = 0.0
        self._xruns = 0
        self._lock = threading.Lock()

    # -- lifecycle ----------------------------------------------------------

    def start(self, wait_s: float = 4.0) -> None:
        """Launch the capture helper and wait briefly for it to open the device.

        Raises RuntimeError if the helper reports that the device cannot be opened. A
        helper that is merely slow is left to finish on its own: audio starts flowing
        whenever it gets there, and ``ensure_alive`` gives it time before judging.
        """
        self._wanted = True             # from here on the monitor keeps a helper alive
        with self._lock:
            if self._stream is not None:
                return
            proc = subprocess.Popen(
                [
                    _console_python(), "-P", str(_HELPER),
                    str(self.sample_rate), str(self.blocksize), str(self.channels),
                    "default" if self.device is None else str(self.device),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_CREATE_NO_WINDOW,
            )
            opened = threading.Event()
            self._stream = proc
            self._opened = opened
            self._open_error = ""
            self._spawned_at = time.monotonic()
            self._last_frame = self._spawned_at     # grace until the first block
        threading.Thread(
            target=self._pump, args=(proc, opened), name="audio-pump", daemon=True
        ).start()
        threading.Thread(
            target=self._relay_stderr, args=(proc,), name="audio-stderr", daemon=True
        ).start()

        if not opened.wait(wait_s):
            _log.warning("capture helper is slow to start - carrying on, it will catch up")
            return
        if self._open_error:
            error = self._open_error
            self._drop_helper()
            raise RuntimeError(f"could not open the microphone: {error}")

    def stop(self) -> None:
        self._wanted = False
        self._drop_helper()

    def _drop_helper(self) -> None:
        with self._lock:
            proc, self._stream = self._stream, None
        if not isinstance(proc, subprocess.Popen):
            return
        # Closing stdin is the polite signal (the helper exits on EOF); the kills make
        # sure of it. The venv's python.exe is a launcher that runs the real interpreter
        # as a child, so the pid the helper reported is the one that matters.
        try:
            proc.stdin.close()
        except Exception:
            pass
        real_pid = getattr(proc, "helper_pid", None)
        if real_pid:
            try:
                os.kill(real_pid, signal.SIGTERM)
            except OSError:
                pass
        try:
            proc.kill()
            proc.wait(timeout=2.0)
        except Exception:
            pass
        # stdout is left for the pump thread to close: closing a pipe another thread
        # is blocked reading deadlocks on Windows.

    def restart(self) -> None:
        """Replace the capture process with a fresh one.

        A new process re-enumerates devices from scratch (PortAudio has no hotplug
        support) and shares nothing with the old one, so it is both the device-change
        path and the recovery path for a stream that has gone silent.
        """
        _log.info("restarting audio (fresh capture process)")
        self._drop_helper()
        self.preroll.clear()            # audio from before the gap is not pre-roll
        self.start()

    # -- capture ------------------------------------------------------------

    def _pump(self, proc: subprocess.Popen, opened: threading.Event) -> None:
        """Read the helper's header, then its audio blocks, until the pipe closes."""
        record = 1 + self.blocksize * self.channels * 2
        try:
            line = proc.stdout.readline()
            try:
                info = json.loads(line) if line else {}
            except ValueError:
                info = {}
            if not info.get("ok"):
                self._open_error = info.get("error") or "capture helper exited before opening"
                return
            proc.helper_pid = info.get("pid")
            self._last_frame = time.monotonic()     # fresh grace now the device is open
            opened.set()
            _log.info(
                "audio stream open: %s @ %d Hz, block %d",
                info.get("device", "?"), self.sample_rate, self.blocksize,
            )
            while True:
                data = proc.stdout.read(record)
                if len(data) < record or self._stream is not proc:
                    break
                self._on_block(data[1:], data[0])
        except Exception:
            _log.debug("audio pump stopped", exc_info=True)
        finally:
            opened.set()
            if self._stream is proc:
                # It died on its own (a crash in the audio stack lands here, not in
                # the app). Mark the stream stale so the monitor replaces it promptly.
                _log.warning("capture helper exited unexpectedly (code %s)", proc.poll())
                self._last_frame = time.monotonic() - 60.0
            for pipe in (proc.stdout, proc.stdin):
                try:
                    pipe.close()
                except Exception:
                    pass

    def _relay_stderr(self, proc: subprocess.Popen) -> None:
        try:
            for raw in proc.stderr:
                text = raw.decode("utf-8", "replace").strip()
                if text:
                    _log.warning("capture helper: %s", text)
        except Exception:
            pass
        finally:
            try:
                proc.stderr.close()
            except Exception:
                pass

    def _on_block(self, buf: bytes, status: int = 0) -> None:
        if status:
            self._xruns += 1
        self._last_frame = time.monotonic()
        self._futile_revives = 0        # real audio arrived: any wedge is over
        self.preroll.push(buf)
        if self._armed.is_set():
            self.frames.put_nowait(buf)
            arr = np.frombuffer(buf, dtype=np.int16)
            if arr.size:
                self._level = float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)) / 32768.0)

    @property
    def alive(self) -> bool:
        """Whether audio has arrived recently.

        The stream runs continuously (always_on), so with a healthy device blocks
        arrive every 32 ms. Waking from standby can leave the stream open but
        permanently silent - WASAPI does not always resume it, and PortAudio never
        notices. Every dictation then captures exactly the stale 600 ms pre-roll and
        nothing else, which is how 'it hears but does not transcribe' looks.
        """
        return self._stream is not None and (time.monotonic() - self._last_frame) < 2.0

    def ensure_alive(self, max_silence: float = 2.0) -> None:
        """Replace the capture process if it has gone quiet. Cheap when healthy.

        ``max_silence`` is how long a gap the caller will tolerate. A dictation about
        to start needs the mic now; the background monitor can afford to let a brief
        stall on a busy machine pass by itself rather than answer it with a restart.
        """
        # Keyed on intent, not on having a helper: a reopen that failed outright leaves
        # no helper behind, and that is exactly when retrying matters most.
        if not self._wanted:
            return
        now = time.monotonic()
        if now - self._last_frame < max_silence:
            return
        if (
            self._stream is not None
            and not self._opened.is_set()
            and now - self._spawned_at < _STARTUP_PATIENCE_S
        ):
            return                      # the helper is still starting up
        # Back off once the device is known-wedged: reopening cannot fix a device
        # that is dead below PortAudio, so stop churning and let the user act on
        # the warning. The slower cadence still picks the stream back up within
        # half a minute of an audio-service restart.
        wait = 30.0 if self.system_dead else 10.0
        if now - self._last_revive < wait:
            return                      # a revival just ran
        # The monitor thread and a starting dictation can both get here at once; two
        # overlapping restarts would each kill the helper the other just launched.
        if not self._revive_lock.acquire(blocking=False):
            return
        try:
            self._last_revive = now
            self._futile_revives += 1
            if self._futile_revives == 3:
                _log.error(
                    "microphone is dead at the system level - streams reopen fine but "
                    "deliver no audio; restart the Windows audio service (admin) or reboot"
                )
            _log.warning(
                "audio stream silent for %.1fs - reviving it", now - self._last_frame
            )
            try:
                self.restart()
            except Exception as exc:
                _log.warning("audio revival failed (will retry): %s", exc)
        finally:
            self._revive_lock.release()

    @property
    def system_dead(self) -> bool:
        """Three straight revivals opened streams that stayed silent.

        That is the signature of the device wedged *below* PortAudio (the SoundWire
        mic after standby): every reopen succeeds and then delivers zero callbacks,
        so nothing this process does can bring audio back. Only an elevated
        ``Restart-Service Audiosrv -Force`` or a reboot helps, and the UI should say
        so instead of letting dictations silently come back empty.
        """
        return self._futile_revives >= 3

    def arm(self, include_preroll: bool = True) -> None:
        """Begin routing audio to the frame queue."""
        self.ensure_alive()             # a dictation is starting: the mic must be real
        while not self.frames.empty():
            try:
                self.frames.get_nowait()
            except queue.Empty:
                break
        if include_preroll:
            pre = self.preroll.snapshot()
            if pre:
                self.frames.put_nowait(pre)
        self._armed.set()

    def disarm(self) -> None:
        self._armed.clear()
        self._level = 0.0

    @property
    def armed(self) -> bool:
        return self._armed.is_set()

    @property
    def level(self) -> float:
        """Most recent RMS level, 0.0-1.0, for the overlay meter."""
        return self._level

    @property
    def xruns(self) -> int:
        return self._xruns

    def drain(self, timeout: float = 0.0) -> bytes:
        """Pull everything currently queued."""
        out = bytearray()
        try:
            while True:
                out.extend(self.frames.get(timeout=timeout) if timeout else self.frames.get_nowait())
                timeout = 0.0
        except queue.Empty:
            pass
        return bytes(out)


def list_input_devices() -> list[tuple[int, str, int]]:
    import sounddevice as sd            # CLI-only: keeps PortAudio out of the daemon

    devices = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev.get("max_input_channels", 0) > 0:
            devices.append((idx, dev["name"], dev["max_input_channels"]))
    return devices


def default_input_name() -> str:
    try:
        import sounddevice as sd


        return sd.query_devices(kind="input").get("name", "?")
    except Exception:
        return "?"


def pcm_to_float(pcm: bytes) -> np.ndarray:
    return np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0


def pcm_to_wav(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    """Wrap raw PCM in a WAV container for providers that want a file upload."""
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def duration_ms(pcm: bytes, sample_rate: int = 16000, channels: int = 1) -> int:
    return int(len(pcm) / 2 / channels / sample_rate * 1000)
