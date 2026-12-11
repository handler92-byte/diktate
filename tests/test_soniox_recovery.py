"""A dictation must survive the connection under it dying.

The failure this pins down: a Soniox connection went dead a moment into a 36-second
dictation. Sending kept "working", nothing came back, and the session only found out
when it asked for the final transcript - after which the whole utterance was redone on
the offline engine: 23 seconds of apparent freeze, and Hebrew rendered as English
gibberish. A session now notices the silence within seconds, reconnects, and replays the
audio the dead connection never finalised.

Scripted fake websockets stand in for the server, so every path is deterministic.
"""

import json
import queue
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.asr import soniox  # noqa: E402
from diktate.asr.base import AsrRequest, AsrUnavailable  # noqa: E402
from diktate.config import SonioxConfig  # noqa: E402

soniox.STALL_S = 0.5            # production: 4 s
failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


class FakeWS:
    def __init__(self):
        self.sent: list = []
        self.inbox: queue.Queue = queue.Queue()
        self.closed = False

    def send(self, data):
        if self.closed:
            raise ConnectionError("connection is closed")
        self.sent.append(data)

    def __iter__(self):
        while True:
            item = self.inbox.get()
            if item is None:
                return
            if isinstance(item, Exception):
                raise item
            yield item

    def close(self):
        self.closed = True
        self.inbox.put(None)

    # -- test controls --
    def say(self, *words, **extra):
        """Finalise tokens: each is text, or (text, start_ms)."""
        payload = dict(extra)
        payload["tokens"] = [
            {"text": w[0], "start_ms": w[1], "is_final": True} if isinstance(w, tuple)
            else {"text": w, "is_final": True}
            for w in words
        ]
        self.inbox.put(json.dumps(payload))

    def fin_after(self, delay):
        threading.Timer(delay, lambda: self.say(soniox.FIN_SENTINEL)).start()

    def audio_bytes(self):
        return sum(len(x) for x in self.sent if isinstance(x, bytes))

    def finalize_requests(self):
        return sum(1 for x in self.sent if isinstance(x, str) and "finalize" in x)


CHUNK = b"\x01\x00" * 512                      # 32 ms at 16 kHz
BYTES_PER_MS = 32


def feed(session, n):
    for _ in range(n):
        session.feed(CHUNK)


def make(*replacements):
    """A session on ws1 whose reconnects hand out `replacements` in order."""
    first = FakeWS()
    pool = list(replacements)
    calls = []

    def reconnect():
        calls.append(1)
        nxt = pool.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt

    session = soniox.SonioxSession(first, SonioxConfig(), AsrRequest(), reconnect=reconnect)
    return session, first, calls


print("=== a connection that goes silent mid-dictation ===")
ws2 = FakeWS()
session, ws1, calls = make(ws2)
feed(session, 30)                              # 960 ms of speech
ws1.say(("hello", 0), (" wor", 400))           # finalised text ends mid-word
time.sleep(0.7)                                # ...and then nothing: the stall
feed(session, 1)
check("it reconnected once", len(calls), 1)
total = 31 * len(CHUNK)
resume = (400 - 60) * BYTES_PER_MS             # the last word's start, less a lead-in
check("and replayed from the start of the last word", ws2.audio_bytes(), total - resume)
check("the half word is not kept", session.partial(), "hello")
ws2.say((" world", 60))
feed(session, 5)
time.sleep(0.1)
check("new audio goes to the new connection", ws2.audio_bytes(), total - resume + 5 * len(CHUNK))
check("live text continues across the seam", session.partial(), "hello world")
ws2.fin_after(0.1)
result = session.finalize()
check("the transcript is whole", result.text, "hello world")
check("the dead connection was not asked to finalise", ws1.finalize_requests(), 0)

print("\n=== a connection that errors mid-dictation ===")
ws2 = FakeWS()
session, ws1, calls = make(ws2)
feed(session, 10)
ws1.say(("one", 0), (" two", 150))
time.sleep(0.05)
ws1.inbox.put(ConnectionError("no close frame received or sent"))
time.sleep(0.1)
feed(session, 1)
check("it reconnected", len(calls), 1)
check("replaying from the last word", ws2.audio_bytes(), 11 * len(CHUNK) - 90 * BYTES_PER_MS)
ws2.say((" two", 60))
ws2.fin_after(0.1)
check("and finished normally, nothing doubled", session.finalize().text, "one two")

print("\n=== a new stream's first token has no leading space ===")
ws2 = FakeWS()
session, ws1, calls = make(ws2)
feed(session, 10)
ws1.say(("one", 0), (" tw", 150))
time.sleep(0.05)
ws1.inbox.put(ConnectionError("reset"))
time.sleep(0.1)
feed(session, 1)
ws2.inbox.put(json.dumps({"tokens": [{"text": "tw", "start_ms": 60}]}))   # a partial
time.sleep(0.1)
check("live text is spaced at the seam", session.partial(), "one tw")
ws2.say(("two", 60), (" three", 300))
ws2.fin_after(0.1)
check("and so is the final text", session.finalize().text, "one two three")

print("\n=== no word boundary to resume from ===")
ws2 = FakeWS()
session, ws1, calls = make(ws2)
feed(session, 10)
ws1.say(("hel", 0))                            # one unfinished word, nothing before it
time.sleep(0.05)
ws1.inbox.put(ConnectionError("reset"))
time.sleep(0.1)
feed(session, 1)
check("the whole connection is replayed", ws2.audio_bytes(), 11 * len(CHUNK))
ws2.say(("hello", 0))
ws2.fin_after(0.1)
check("and its fragment discarded", session.finalize().text, "hello")

print("\n=== a second drop resumes relative to the second connection ===")
ws2, ws3 = FakeWS(), FakeWS()
session, ws1, calls = make(ws2, ws3)
feed(session, 20)                              # 640 ms
ws1.say(("a", 0), (" b", 200))
time.sleep(0.05)
ws1.inbox.put(ConnectionError("reset"))
time.sleep(0.1)
feed(session, 1)                               # ws2 now starts at 140 ms
ws2.say((" b", 60), (" c", 300))               # i.e. 440 ms into the dictation
time.sleep(0.05)
ws2.inbox.put(ConnectionError("reset"))
time.sleep(0.1)
feed(session, 1)
check("offsets accumulate", ws3.audio_bytes(), 22 * len(CHUNK) - (140 + 300 - 60) * BYTES_PER_MS)
ws3.say((" c", 60))
ws3.fin_after(0.1)
check("text from all three connections joins up", session.finalize().text, "a b c")

print("\n=== the connection dies at the very end ===")
ws2 = FakeWS()
session, ws1, calls = make(ws2)
feed(session, 20)
ws1.say(("almost", 0), (" do", 300))
time.sleep(0.05)
threading.Timer(0.1, lambda: ws1.inbox.put(ConnectionError("reset"))).start()
threading.Timer(0.3, lambda: (ws2.say((" done", 60)), ws2.say(soniox.FIN_SENTINEL))).start()
result = session.finalize(timeout_s=2.0)
check("finalisation survives it", result.text, "almost done")
check("the replacement was asked to finalise", ws2.finalize_requests(), 1)
check("and got the audio from the last word on", ws2.audio_bytes(), 20 * len(CHUNK) - 240 * BYTES_PER_MS)

print("\n=== reconnecting fails: hand over to the fallback, promptly ===")
session, ws1, calls = make(OSError("network unreachable"))
feed(session, 10)
time.sleep(0.7)
feed(session, 5)                               # stall noticed, reconnect fails
started = time.monotonic()
try:
    session.finalize()
    outcome = "returned"
except AsrUnavailable:
    outcome = "AsrUnavailable"
check("the router is told", outcome, "AsrUnavailable")
check("without waiting out a timeout", time.monotonic() - started < 0.5, True)
check("after a single attempt", len(calls), 1)

print("\n=== the server refuses us: reconnecting cannot help ===")
session, ws1, calls = make(FakeWS())
feed(session, 3)
ws1.say(error_code=401, error_message="Incorrect API key")
time.sleep(0.1)
feed(session, 3)
try:
    session.finalize()
    outcome = "returned"
except AsrUnavailable as exc:
    outcome = "401" in str(exc)
check("a refusal is reported as such", outcome, True)
check("and never retried", len(calls), 0)

print("\n=== a flapping connection does not loop forever ===")
a, b, c = FakeWS(), FakeWS(), FakeWS()
session, ws1, calls = make(a, b, c)
for ws in (ws1, a, b):
    feed(session, 3)
    ws.inbox.put(ConnectionError("reset"))
    time.sleep(0.1)
    feed(session, 1)
try:
    session.finalize()
    outcome = "returned"
except AsrUnavailable:
    outcome = "AsrUnavailable"
check("it gives up after the budget", (len(calls), outcome), (soniox.MAX_RECONNECTS, "AsrUnavailable"))

print("\n=== a healthy stream is untouched ===")
session, ws1, calls = make(FakeWS())
for i in range(20):
    session.feed(CHUNK)
    if i % 5 == 0:
        ws1.say()                              # the server's routine heartbeat
    time.sleep(0.02)
ws1.say("fine")
ws1.fin_after(0.05)
check("no reconnects", (session.finalize().text, len(calls)), ("fine", 0))

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("soniox recovery OK")
