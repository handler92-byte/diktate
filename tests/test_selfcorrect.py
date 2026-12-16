"""Does the cleanup pass handle repetitions and spoken self-corrections?

The behaviour asked for: saying something, correcting yourself, and having only the
corrected version land - the way Wispr Flow does it.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate import config as cfgmod  # noqa: E402
from diktate.post.llm import LlmFormatter  # noqa: E402

# (spoken, must appear, must NOT appear)
CASES = [
    ("send the invoice on Tuesday, sorry, on Wednesday",
     ["Wednesday"], ["Tuesday", "sorry"]),
    ("call David, I mean Daniel, about the contract",
     ["Daniel"], ["David", "I mean"]),
    ("the the report is is ready",
     ["report", "ready"], ["the the", "is is"]),
    ("I think we should, no wait, let's just postpone it to next week",
     ["postpone"], ["no wait"]),
    ("it costs fifty, actually sixty shekels",
     ["sixty"], ["fifty"]),
    ("so um i think we should um deploy it tomorrow",
     ["deploy", "tomorrow"], ["um"]),
    # Hebrew cues, a false start, and a whole retracted question.
    ("אממ, אני מגיעה ביום חמישי, לא רגע, ביום שישי, ואשלח תמונות ב-WhatsApp.",
     ["שישי", "WhatsApp"], ["חמישי", "אממ"]),
    ("ומה לגבי, אממ. מה לגבי כמה עולה אופניים חשמליות? לא, לא חשמליות בעצם, כמה עולה אופניים רגילות?",
     ["רגילות"], ["חשמליות", "אממ", "בעצם"]),
    # A corrected question asked again in full: only the full version stays.
    ("האם יש, אממ, האם יש, אממ, משחק בכדורסל? אה, לא כדורסל, כדורגל בעצם. "
     "האם יש משחק של כדורגל היום בערב, ומי משחק?",
     ["היום בערב", "ומי משחק"], ["כדורסל", "אממ"]),
    # Must NOT over-edit: a legitimate sentence should survive intact.
    ("Please send the updated figures before the end of the day.",
     ["figures", "end of the day"], []),
    ("Is the meeting today? Is the meeting moved to Thursday?",
     ["today", "Thursday"], []),
    ("אני לא יכול להגיע מחר, אבל אני יכול ביום ראשון.",
     ["לא יכול", "ראשון"], []),
]

cfg, _ = cfgmod.load()
cfg.llm.timeout_ms = 15000          # measuring behaviour, not latency
llm = LlmFormatter(cfg.llm)

ok, reason = llm.available()
if not ok:
    print(f"SKIP: {reason}")
    sys.exit(0)

llm.warmup()
print(f"model: {cfg.llm.model}\n")

failures = []
for spoken, must_have, must_not in CASES:
    out, ms, note = llm.format(spoken, ("Kubernetes", "Shutfim"))
    low = out.lower()

    missing = [w for w in must_have if w.lower() not in low]
    leftover = [w for w in must_not if w.lower() in low]
    good = not missing and not leftover and note == "ok"

    print(f"{'PASS' if good else 'FAIL'}  ({ms:4d} ms)")
    print(f"      said : {spoken!r}")
    print(f"      got  : {out!r}")
    if missing:
        print(f"      MISSING: {missing}")
    if leftover:
        print(f"      SHOULD HAVE REMOVED: {leftover}")
    if note != "ok":
        print(f"      note: {note}")
    if not good:
        failures.append(spoken[:40])
    print()

if failures:
    print(f"{len(failures)} case(s) not handled: {failures}")
    sys.exit(1)
print("self-correction handling OK")
