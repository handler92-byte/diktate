# Engine evaluation — how to read this

`eval/run.py` writes `report.md` next to this file. The columns:

| column | meaning |
|---|---|
| `WER` | word error rate, all utterances |
| `CER` | character error rate — more meaningful for Hebrew, where one prefix clitic changes a whole token |
| `he WER` / `en WER` | error rate over Hebrew and Latin reference tokens separately |
| `terms` | English terms preserved in Latin script, all buckets |
| **`mixed`** | **the same, restricted to Hebrew sentences containing English terms** |
| `flip` | share of Latin reference words that came back in Hebrew script |
| `p50` / `p90` | latency in ms, measured from end of speech |

**`mixed` is the column that decides which engine ships.** Plain WER can actively mislead
here: a model that renders "Kubernetes" as "קוברנטיס" takes a single substitution penalty
while producing output that is useless for dictating technical English inside Hebrew.

`he WER` next to `en WER` is the catastrophic-forgetting detector. A Hebrew-finetuned model
is expected to show an excellent Hebrew figure beside a collapsed Latin one.

## Decision rule

Fixed in `eval/score.py:verdict()` before any results exist, so the outcome cannot be
rationalised after the fact:

- `mixed ≥ 90%` **and** `p90 ≤ 900 ms` → ship as primary, and do not build a language router.
- `mixed < 70%` → reject for general use, whatever its Hebrew WER says.
- `p90 > 2500 ms` → offline fallback only; never route to it while online.
