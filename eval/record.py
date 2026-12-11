"""Record the evaluation corpus.

Twenty-five utterances in your real voice, real microphone, real room. That is enough to
see a 2x difference between models and few enough that you will actually type out the
reference transcripts by hand.

The stratification is deliberate. Bucket 4 - Hebrew sentences containing English technical
terms - is the one that decides the whole architecture, because published Hebrew WER is
measured on monolingual corpora and nobody benchmarks code-switching.

Usage:
    python eval/record.py            # record any prompts not yet done
    python eval/record.py --redo 007 # re-record one
    python eval/record.py --list
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.audio import capture  # noqa: E402

CORPUS = Path(__file__).resolve().parent / "corpus"

# (bucket, suggested prompt, english terms that must survive in Latin script)
PROMPTS: list[tuple[str, str, list[str]]] = [
    ("en_clean", "Hi, just checking whether we are still on for tomorrow at ten.", []),
    ("en_clean", "Please send me the updated figures before the end of the day.", []),
    ("en_clean", "I think the second option makes more sense, but let's discuss it.", []),
    ("en_clean", "Remind me to call the accountant about the quarterly filing.", []),
    ("en_clean", "Can you summarise the main points from that meeting for me?", []),

    ("en_tech", "Deploy the Kubernetes cluster and check the Docker logs afterwards.",
     ["Kubernetes", "Docker"]),
    ("en_tech", "Open a pull request against the main branch and tag me for review.",
     ["pull request"]),
    ("en_tech", "The Anthropic API key is stored in the environment, not in the repo.",
     ["Anthropic", "API"]),
    ("en_tech", "Run the migration on staging first, then on production.", ["staging", "production"]),

    ("he_mono", "שלום, אני רוצה לבדוק מתי הפגישה הבאה שלנו.", []),
    ("he_mono", "צריך לשלוח את המסמכים לביטוח לאומי עד סוף החודש.", []),
    ("he_mono", "תזכיר לי להתקשר אליו מחר בבוקר בבקשה.", []),
    ("he_mono", "אני חושב שזה הפתרון הכי טוב שיש לנו כרגע.", []),

    # --- the bucket that decides the architecture ---------------------------
    ("he_en_mixed", "צריך לעשות deploy ל-Kubernetes לפני שאני שולח את ה-PR.",
     ["deploy", "Kubernetes", "PR"]),
    ("he_en_mixed", "תשלח לי את ה-invoice במייל עד מחר בבוקר.", ["invoice"]),
    ("he_en_mixed", "פתחתי issue חדש ב-GitHub, תסתכל עליו כשיהיה לך זמן.",
     ["issue", "GitHub"]),
    ("he_en_mixed", "ה-API לא עובד טוב, צריך לבדוק את ה-logs.", ["API", "logs"]),
    ("he_en_mixed", "שמרתי את הקובץ ב-OneDrive, תוריד אותו משם.", ["OneDrive"]),
    ("he_en_mixed", "אני צריך לעשות update ל-database לפני ה-meeting.",
     ["update", "database", "meeting"]),
    ("he_en_mixed", "שלח את זה ל-Shutfim ותעדכן את ה-spreadsheet.", ["Shutfim", "spreadsheet"]),

    ("switch", "I spoke to him yesterday, אבל הוא אמר שזה לא מתאים לו.", []),
    ("switch", "בוא נתחיל עם זה, and then we can decide about the rest.", []),
    ("switch", "The deadline is Thursday, אז צריך להזדרז עם המסמכים.", ["deadline"]),

    ("adversarial", "So I was thinking, um, maybe we should, no wait, "
                    "actually let's just postpone it to next week.", []),
    ("adversarial", "צריך לבדוק את זה מהר מאוד כי אין לנו הרבה זמן והלקוח מחכה לתשובה.", []),
]


def slug(i: int) -> str:
    return f"{i + 1:03d}"


def record_one(index: int, engine: capture.AudioEngine) -> None:
    bucket, prompt, terms = PROMPTS[index]
    name = slug(index)
    CORPUS.mkdir(parents=True, exist_ok=True)

    print(f"\n[{name}] bucket: {bucket}")
    print(f"  say: {prompt}")
    if terms:
        print(f"  these must stay in Latin script: {', '.join(terms)}")
    input("  press Enter, speak, then press Enter again to stop... ")

    engine.arm(include_preroll=True)
    input("  recording - press Enter when done ")
    engine.disarm()
    pcm = engine.drain()

    (CORPUS / f"{name}.wav").write_bytes(capture.pcm_to_wav(pcm))
    (CORPUS / f"{name}.ref.txt").write_text(prompt, encoding="utf-8")
    (CORPUS / f"{name}.meta.json").write_text(
        json.dumps(
            {"bucket": bucket, "english_terms": terms, "audio_ms": capture.duration_ms(pcm)},
            ensure_ascii=False, indent=2,
        ),
        encoding="utf-8",
    )
    print(f"  saved {capture.duration_ms(pcm)} ms")
    print("  NOTE: edit the .ref.txt if you said something different from the prompt.")


def main() -> int:
    args = sys.argv[1:]

    if "--list" in args:
        for i, (bucket, prompt, _) in enumerate(PROMPTS):
            done = "x" if (CORPUS / f"{slug(i)}.wav").exists() else " "
            print(f"[{done}] {slug(i)}  {bucket:12s} {prompt[:60]}")
        return 0

    engine = capture.AudioEngine(preroll_ms=600)
    engine.start()
    try:
        if "--redo" in args:
            idx = int(args[args.index("--redo") + 1]) - 1
            record_one(idx, engine)
            return 0

        todo = [i for i in range(len(PROMPTS)) if not (CORPUS / f"{slug(i)}.wav").exists()]
        if not todo:
            print(f"All {len(PROMPTS)} utterances recorded in {CORPUS}")
            return 0
        print(f"{len(todo)} of {len(PROMPTS)} still to record. Ctrl+C to stop; progress is kept.")
        for i in todo:
            record_one(i, engine)
    except KeyboardInterrupt:
        print("\nstopped - rerun to continue")
    finally:
        engine.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
