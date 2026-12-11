"""A provider that reports itself DOWN must be able to come back.

The bug this pins down: Soniox set its own health to DOWN when a connection failed, and
cleared it again only inside open() - which the router refuses to call on a provider that
says it is down. One failed connection therefore exiled the cloud engine for the lifetime
of the process. Every dictation after it went to the local model, which is batch-only, so
the live partial text vanished too: the overlay jumped straight from Listening to
Transcribing with nothing in between.

Also covers the dictation that was lost outright when the stream failed to open: the frame
generator had not been touched, so the fallback transcribed an empty buffer.
"""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.asr.base import (  # noqa: E402
    AsrProvider,
    AsrRequest,
    AsrSession,
    AsrUnavailable,
    Health,
    HealthFlag,
    TranscriptResult,
)
from diktate.asr.router import ProviderRouter  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


# --- doubles ------------------------------------------------------------------

class FlakyStream(AsrProvider):
    """Streaming provider that fails to open until told otherwise."""

    name = "flaky"
    supports_streaming = True
    requires_network = True

    def __init__(self, ttl_s=0.15):
        self._health = HealthFlag(ttl_s=ttl_s)
        self.fail = True
        self.opens = 0

    def available(self):
        return True, ""

    def health(self):
        return self._health.value

    def open(self, req):
        self.opens += 1
        if self.fail:
            self._health.down()
            raise AsrUnavailable("flaky connect failed: did not receive a valid HTTP response")
        self._health.ok()
        return ScriptedSession()


class ScriptedSession(AsrSession):
    def __init__(self):
        self.fed = 0
        self._words = []

    def feed(self, pcm):
        self.fed += len(pcm)
        self._words.append("word")

    def partial(self):
        return " ".join(self._words)

    def finalize(self, timeout_s=8.0):
        return TranscriptResult(text=" ".join(self._words), provider="flaky")

    def abort(self):
        pass


class Batch(AsrProvider):
    name = "batch"
    supports_streaming = False
    requires_network = False

    def __init__(self):
        self.pcm_bytes = 0

    def available(self):
        return True, ""

    def transcribe(self, pcm, req):
        self.pcm_bytes = len(pcm)
        return TranscriptResult(text=f"batch heard {len(pcm)} bytes", provider="batch")


def frames(n=5, size=512):
    for _ in range(n):
        yield b"\x00" * size


# --- the flag itself ----------------------------------------------------------

print("=== HealthFlag ===")
flag = HealthFlag(ttl_s=0.1)
check("starts OK", flag.value, Health.OK)
flag.down()
check("down is DOWN", flag.value, Health.DOWN)
time.sleep(0.15)
check("DOWN lapses on its own", flag.value, Health.OK)
flag.degraded()
check("degraded is DEGRADED", flag.value, Health.DEGRADED)
flag.ok()
check("ok() clears immediately", flag.value, Health.OK)

# --- the router ---------------------------------------------------------------

print("\n=== a down provider is skipped, then tried again ===")
flaky, batch = FlakyStream(ttl_s=0.15), Batch()
router = ProviderRouter({"flaky": flaky, "batch": batch}, ["flaky", "batch"])

check("picks the primary first", router.select()[0].name, "flaky")
flaky._health.down()
check("skips it while down", router.select()[0].name, "batch")
check("and says why", "retry" in router.select()[1][0], True)
time.sleep(0.2)
check("offers it again once the verdict lapses", router.select()[0].name, "flaky")

print("\n=== audio is not lost when the stream will not open ===")
req = AsrRequest()
notes = []
result = router.run(frames(5), req, on_status=notes.append)
check("the user is told about the detour", len(notes), 1)
check("the fallback answered", result.provider, "batch")
check("the fallback got every frame", batch.pcm_bytes, 5 * 512)
check("one strike, not benched for the cooldown", router._strikes.get("flaky"), 1)
check("no cooldown yet", "flaky" in router._cooldowns, False)
check("but held out while its own verdict stands", router.select()[0].name, "batch")

print("\n=== streaming recovers and emits partials ===")
flaky.fail = False
time.sleep(0.2)          # let the DOWN verdict lapse, as it would after 45 s in production
seen = []
result = router.run(frames(3), req, on_partial=seen.append)
check("the primary answered", result.provider, "flaky")
check("partial text arrived while speaking", seen, ["word", "word word", "word word word"])
check("strikes cleared after success", router._strikes.get("flaky"), None)

print("\n=== a wedged mic raises system_dead, real audio clears it ===")
from diktate.audio.capture import AudioEngine  # noqa: E402

eng = AudioEngine()
eng._stream = object()                     # pretend a capture helper is running
eng._wanted = True
eng.restart = lambda: None                 # reopening never helps on a wedged device
eng._last_frame = time.monotonic() - 60.0  # silent for a minute

eng._last_revive = 0.0
eng.ensure_alive()
eng._last_revive = 0.0
eng.ensure_alive()
check("two futile revivals are not yet a verdict", eng.system_dead, False)
eng._last_revive = 0.0
eng.ensure_alive()
check("three futile revivals mean the device is wedged", eng.system_dead, True)

eng._last_revive = time.monotonic() - 15.0
before = eng._futile_revives
eng.ensure_alive()
check("revive loop backs off once wedged (15s < 30s)", eng._futile_revives, before)

eng._on_block(b"\x00" * 1024)
check("one real audio frame clears the verdict", eng.system_dead, False)
check("and the stream counts as alive again", eng.alive, True)

print("\n=== revival policy around the capture helper ===")
calls = []
eng = AudioEngine()
eng.restart = lambda: calls.append("restart")
eng._last_frame = time.monotonic() - 60.0
eng.ensure_alive()
check("never started: nothing to revive", calls, [])

eng._wanted = True                         # started, but the reopen failed outright
eng._stream = None
eng.ensure_alive()
check("a failed reopen is retried, not abandoned", calls, ["restart"])

calls.clear()
eng._last_revive = 0.0
eng._stream = object()
eng._opened.clear()                        # helper launched, device not open yet
eng._spawned_at = time.monotonic() - 5.0
eng.ensure_alive()
check("a helper still starting up is left alone", calls, [])
eng._spawned_at = time.monotonic() - 45.0
eng.ensure_alive()
check("but not forever", calls, ["restart"])

calls.clear()
eng._last_revive = 0.0
eng._opened.set()
eng._last_frame = time.monotonic() - 3.0
eng.ensure_alive(max_silence=4.0)
check("the monitor lets a 3s stall pass", calls, [])
eng.ensure_alive()
check("a starting dictation does not", calls, ["restart"])

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all good")
