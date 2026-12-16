"""The cleanup pass may tidy a dictation; it may not shorten what was said.

Measured over three months of real use, the LLM cleanup was removing 2-3% of the words
of substance and whole clauses from about one dictation in twenty - a rambling sentence
looks like a false start, and "keep only the completed version" did the rest. The prompt
is now conservative, and this is the check that holds whatever the model does: a result
that drops too much is thrown away and the transcript is inserted as heard.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.config import LlmConfig  # noqa: E402
from diktate.post import llm  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


print("=== what counts as loss ===")
check("punctuation and case are free", llm.content_loss("so i think we should go", "So, I think we should go."), (0, 6))
check("fillers are free", llm.content_loss("um so uh we should go", "So we should go."), (0, 4))
check("Hebrew fillers are free", llm.content_loss("אה אני חושב אמ שכן", "אני חושב שכן."), (0, 3))
check("a stutter is free (the word is still there)", llm.content_loss("send the the report", "Send the report.")[0], 0)
check("a retracted slip costs the slip, not the cue", llm.content_loss("send it Tuesday sorry Wednesday", "Send it Wednesday.")[0], 1)
check("a restarted phrase is free", llm.content_loss("ומה לגבי ומה לגבי המחיר", "ומה לגבי המחיר?")[0], 0)
check("a retracted Hebrew question costs only what vanished", llm.content_loss(
    "ומה לגבי, אממ. מה לגבי כמה עולה אופניים חשמליות? לא, לא חשמליות בעצם, כמה עולה אופניים רגילות?",
    "מה לגבי כמה עולה אופניים רגילות?")[0], 3)
check("a dropped negation still counts", llm.content_loss(
    "I can not come tomorrow", "I can come tomorrow.")[0], 1)
check("rewording that keeps the count is not loss", llm.content_loss("the comittee met", "The committee met.")[0], 0)
check("a dropped clause is", llm.content_loss(
    "they are being reviewed and I would not necessarily create a new case for them yet",
    "They are being reviewed.")[0], 12)

print("\n=== the verdict ===")
short = "send it Tuesday sorry Wednesday and copy Rachel"
check("ordinary tidying of a short dictation passes", llm.loses_too_much(short, "Send it Wednesday and copy Rachel.")[0], False)

long_in = " ".join(f"word{i}" for i in range(80))
check("up to an eighth of a long one passes", llm.loses_too_much(long_in, " ".join(f"word{i}" for i in range(70)))[0], False)
check("more than an eighth does not", llm.loses_too_much(long_in, " ".join(f"word{i}" for i in range(69)))[0], True)

medium = " ".join(f"word{i}" for i in range(30))
check("six words is always allowed", llm.loses_too_much(medium, " ".join(f"word{i}" for i in range(24)))[0], False)
check("seven from thirty is not", llm.loses_too_much(medium, " ".join(f"word{i}" for i in range(23)))[0], True)

check("a retracted Hebrew question passes", llm.loses_too_much(
    "ומה לגבי, אממ. מה לגבי כמה עולה אופניים חשמליות? לא, לא חשמליות בעצם, כמה עולה אופניים רגילות?",
    "מה לגבי כמה עולה אופניים רגילות?")[0], False)
check("a real fifteen-word loss is still rejected", llm.loses_too_much(
    "I need the report by Friday because the client meeting moved and we have to prepare slides "
    "for the board review",
    "I need the report by Friday.")[0], True)

print("\n=== fillers are removed before the cleanup pass (post/pipeline.py) ===")
from diktate.config import InjectConfig, PostConfig  # noqa: E402
from diktate.post import pipeline  # noqa: E402

inject_plain = InjectConfig()
inject_plain.rtl_mark = False


def tidy(s):
    return pipeline.run(s, None, PostConfig(), inject_plain).text


check("English fillers", tidy("Um, send it, uh, today."), "Send it, today.")
check("Hebrew fillers", tidy("אממ, אני מגיעה ביום שישי."), "אני מגיעה ביום שישי.")
check("a filler before a full stop", tidy("ומה לגבי, אממ. מה לגבי המחיר?"), "ומה לגבי. מה לגבי המחיר?")
check("words that only start like a filler stay", tidy("send the umbrella"), "Send the umbrella")
check("Hebrew words that contain a filler stay", tidy("האמת שאמא אמרה"), "האמת שאמא אמרה")
check("a negation is never touched", tidy("אני לא יכול להגיע מחר, אבל אני יכול ביום ראשון."),
      "אני לא יכול להגיע מחר, אבל אני יכול ביום ראשון.")

print("\n=== format() refuses an over-eager result ===")


class Block:
    def __init__(self, text):
        self.parsed = {"text": text}


class Resp:
    def __init__(self, text):
        self.content = [Block(text)]


class FakeClient:
    def __init__(self, answer):
        self.answer = answer
        self.messages = self

    def create(self, **kwargs):
        return Resp(self.answer)


spoken = ("the three cases are being investigated because they are really weird decisions and they are "
          "being reviewed I would not necessarily create new cases for them we should be more cautious")
fmt = llm.LlmFormatter(LlmConfig())
fmt._client = FakeClient("The three cases are being investigated. We should be more cautious.")
text, _, note = fmt.format(spoken)
check("the transcript goes in as heard", text, spoken)
check("and the log says why", note.startswith("rejected: removed"), True)

fmt._client = FakeClient(
    "The three cases are being investigated because they are really weird decisions, and they are being "
    "reviewed. I would not necessarily create new cases for them. We should be more cautious."
)
text, _, note = fmt.format(spoken)
check("a faithful cleanup is accepted", (note, text.startswith("The three cases")), ("ok", True))

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("cleanup guard OK")
