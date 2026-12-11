"""Glossary safety checks, using correction pairs of the kinds found in a real Wispr Flow database."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.post.glossary import Glossary, is_safe_alias  # noqa: E402
from diktate.learn import miner  # noqa: E402

failures = []


def check(label, got, want):
    ok = got == want
    if not ok:
        failures.append(f"{label}: got {got!r}, want {want!r}")
    print(f"{'PASS' if ok else 'FAIL'}  {label}: {got!r}")


print("=== alias safety (pairs of the kinds found in a real Wispr dictionary) ===")
# These must be ACCEPTED: genuine misrecognitions.
for alias, term in [
    ("merbil.example", "marbel.example"),
    ("Yonaton", "Yonatan"),
    ("Superlander", "Superland"),
    ("Kinerets", "Kineret"),
    ("Weather_api_report_service_key", "Weather_Report_Service_API_KEY"),
]:
    ok, reason = is_safe_alias(alias, term)
    check(f"accept {alias!r}->{term!r}", ok, True)

# These must be REJECTED: they would silently corrupt ordinary text.
for alias, term, why in [
    ("drive", "onedrive", "common word inside the term"),
    ("window", "windows", "common word inside the term"),
    ("Sarah", "David", "unrelated names"),
    ("Lumi", "BTL", "abbreviation, not a misrecognition"),
    ("the", "there", "too short"),
]:
    ok, reason = is_safe_alias(alias, term)
    check(f"reject {alias!r}->{term!r} ({why})", ok, False)

print("\n=== replacement behaviour ===")
with tempfile.TemporaryDirectory() as tmp:
    g = Glossary(Path(tmp) / "glossary.jsonl")
    g.add("onedrive", alias="drive")          # alias must be dropped
    g.add("marbel.example", alias="merbil.example")  # alias must be kept
    g.add("Yonatan", alias="Yonaton")

    check("dangerous alias not stored", g._terms["onedrive"].aliases, [])
    check("safe alias stored", g._terms["marbel.example"].aliases, ["merbil.example"])

    text = "I need to drive to the office and email merbil.example about Yonaton"
    out, n = g.apply_aliases(text)
    check("ordinary word 'drive' untouched", "drive to the office" in out, True)
    check("domain corrected", "marbel.example" in out, True)
    check("name corrected", "Yonatan" in out, True)
    check("replacement count", n, 2)

    # Word boundaries: a term must not match inside a larger word.
    g2 = Glossary(Path(tmp) / "g2.jsonl")
    g2.add("Superland", alias="Superlander")
    out2, n2 = g2.apply_aliases("we went to Superlanders yesterday")
    check("no match inside a longer word", n2, 0)

    out3, n3 = g2.apply_aliases("we went to Superlander yesterday")
    check("exact word matches", ("Superland yesterday" in out3, n3), (True, 1))

    # Budgets differ per engine.
    g3 = Glossary(Path(tmp) / "g3.jsonl")
    for i in range(300):
        g3.add(f"Term{i:03d}")
    check("soniox budget", len(g3.terms_for("soniox")), 200)
    check("groq budget", len(g3.terms_for("groq")), 30)
    check("local budget", len(g3.terms_for("local_fw")), 40)

    # Persistence round-trip.
    g3.save()
    reloaded = Glossary(Path(tmp) / "g3.jsonl")
    check("survives save/load", len(reloaded), 300)

print("\n=== correction miner ===")
cands = miner.mine("send it to merbil.example now", "send it to marbel.example now")
check("mines the changed token", (len(cands), cands[0].observed, cands[0].corrected),
      (1, "merbil", "marbel"))

check("ignores identical text", miner.mine("hello there", "hello there"), [])
check("ignores pure rewrites",
      miner.mine("the cat sat", "a completely different sentence entirely"), [])

# The transliteration case: the predicted failure mode of Hebrew-tuned Whisper.
translit = miner.mine("צריך לעשות קוברנטיס עכשיו", "צריך לעשות Kubernetes עכשיו")
check("catches hebrew->latin transliteration",
      [(c.observed, c.corrected) for c in translit], [("קוברנטיס", "Kubernetes")])

print()
if failures:
    print(f"{len(failures)} FAILURE(S):")
    for f in failures:
        print("  -", f)
    sys.exit(1)
print("all glossary checks OK")
