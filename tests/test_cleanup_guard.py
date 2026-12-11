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
check("a stutter costs one word", llm.content_loss("send the the report", "Send the report.")[0], 1)
check("a retracted slip costs its words", llm.content_loss("send it Tuesday sorry Wednesday", "Send it Wednesday.")[0], 2)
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
