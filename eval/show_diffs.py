"""Print reference vs hypothesis for eval results, to sanity-check the scoring."""

import json
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

results = Path(__file__).resolve().parent / "results.jsonl"
rows = [json.loads(line) for line in results.read_text(encoding="utf-8").splitlines() if line]

want = sys.argv[1] if len(sys.argv) > 1 else None
shown = 0
for r in rows:
    if want and want not in r["candidate"]:
        continue
    print(f"--- {r['utterance']} [{r['bucket']}] {r['candidate']}  WER {r['wer']:.2f}")
    print(f"  REF: {r['reference'][:260]}")
    print(f"  HYP: {r['hypothesis'][:260]}")
    print()
    shown += 1
    if shown >= 4:
        break
