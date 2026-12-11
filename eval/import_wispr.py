"""Build an evaluation corpus from Wispr Flow's recordings.

This is the one place the 377 MB of stored audio genuinely earns its keep. Each recording
is paired with a transcript the user edited by hand, which is a far better reference than
reading scripted prompts aloud: it is real speech, in real conditions, with ground truth
the user personally verified.

    python eval/import_wispr.py --inspect     # what format is the audio?
    python eval/import_wispr.py --limit 30    # build the corpus
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.stdout.reconfigure(encoding="utf-8")

from diktate.util.text import dominant_script, tokenize  # noqa: E402

WISPR_DB = Path(os.environ.get("APPDATA", "")) / "Wispr Flow" / "flow.sqlite"
CORPUS = Path(__file__).resolve().parent / "corpus"

_MAGIC = {
    b"RIFF": "wav",
    b"OggS": "ogg/opus",
    b"fLaC": "flac",
    b"\x1a\x45\xdf\xa3": "webm/matroska",
    b"ID3": "mp3",
}


def sniff(blob: bytes) -> str:
    for magic, name in _MAGIC.items():
        if blob.startswith(magic):
            return name
    if blob[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        return "mp3"
    return f"unknown (first bytes: {blob[:12].hex()})"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(f"file:{WISPR_DB.as_posix()}?mode=ro", uri=True, timeout=10)


def inspect() -> None:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT LENGTH(audio), SUBSTR(audio, 1, 16), LENGTH(opusChunks) FROM History "
            "WHERE audio IS NOT NULL LIMIT 5"
        ).fetchall()
    finally:
        conn.close()

    if not rows:
        print("no audio stored")
        return
    print("sample recordings:")
    for size, head, opus_len in rows:
        print(f"  {size:>9,} bytes  format={sniff(bytes(head))}  opusChunks={opus_len or 0:,}")


def build(limit: int = 30, min_chars: int = 40) -> int:
    """Export audio plus the user's corrected transcript as corpus entries."""
    # Two passes: choose rows by transcript alone, then fetch only the audio we need.
    # Reading every blob up front would pull 377 MB into memory for nothing.
    conn = _connect()
    try:
        index = conn.execute(
            "SELECT rowid, COALESCE(NULLIF(TRIM(editedText), ''), formattedText) AS ref "
            "FROM History "
            "WHERE audio IS NOT NULL AND ref IS NOT NULL AND LENGTH(ref) >= ?",
            (min_chars,),
        ).fetchall()
    except sqlite3.Error as exc:
        print(f"could not read history: {exc}")
        conn.close()
        return 0

    if not index:
        print("nothing suitable found")
        conn.close()
        return 0

    # Favour utterances that mix scripts - that is the case no public benchmark covers and
    # the one that decides which engine to use.
    def bucket_of(text: str) -> str:
        """Classify by whether Latin words appear inside Hebrew speech.

        Deliberately not a simple ratio test. A Hebrew sentence carrying a single English
        term - "תספר לי על השימושים ב-Whisper" - is overwhelmingly Hebrew by word count,
        yet it is precisely the case that decides which engine to use, because that is the
        word a Hebrew-finetuned model will transliterate into Hebrew letters.
        """
        script = dominant_script(text)
        if script == "en":
            return "en_clean"
        latin = [t for t in tokenize(text) if dominant_script(t) == "en" and len(t) >= 3]
        return "he_en_mixed" if latin else "he_mono"

    buckets: dict[str, list[tuple[int, str]]] = {}
    for rowid, ref in index:
        buckets.setdefault(bucket_of(ref), []).append((rowid, ref))
    for entries in buckets.values():
        entries.sort(key=lambda e: -len(e[1]))

    print("available in your history:")
    for name in ("he_en_mixed", "he_mono", "en_clean"):
        print(f"  {name:14s} {len(buckets.get(name, []))}")

    # Take everything from the scarce, decision-relevant buckets before filling the rest
    # with English, which is plentiful.
    chosen_ids: list[tuple[int, str, str]] = []
    quota = {"he_en_mixed": limit, "he_mono": max(4, limit // 5), "en_clean": limit}
    for name in ("he_en_mixed", "he_mono", "en_clean"):
        for rowid, ref in buckets.get(name, []):
            if len(chosen_ids) >= limit:
                break
            if sum(1 for c in chosen_ids if c[2] == name) >= quota[name]:
                break
            chosen_ids.append((rowid, ref, name))

    try:
        fmt = sniff(bytes(conn.execute(
            "SELECT SUBSTR(audio, 1, 16) FROM History WHERE rowid = ?",
            (chosen_ids[0][0],),
        ).fetchone()[0]))
    except (sqlite3.Error, IndexError, TypeError):
        conn.close()
        print("could not read audio")
        return 0

    if not fmt.startswith(("wav", "ogg", "flac", "webm", "mp3")):
        conn.close()
        print(f"audio is in an unrecognised container: {fmt}")
        return 0

    ext = {"ogg/opus": "ogg", "webm/matroska": "webm"}.get(fmt, fmt.split("/")[0])
    CORPUS.mkdir(parents=True, exist_ok=True)

    chosen: list[tuple[bytes, str, str]] = []
    for rowid, ref, bucket in chosen_ids:
        row = conn.execute("SELECT audio FROM History WHERE rowid = ?", (rowid,)).fetchone()
        if row and row[0]:
            chosen.append((bytes(row[0]), ref, bucket))
    conn.close()

    written = 0
    for i, (audio, ref, bucket) in enumerate(chosen, 1):
        name = f"w{i:03d}"
        (CORPUS / f"{name}.{ext}").write_bytes(audio)
        (CORPUS / f"{name}.ref.txt").write_text(ref, encoding="utf-8")
        # English terms that must survive in Latin script inside a Hebrew sentence.
        terms = [t for t in tokenize(ref) if dominant_script(t) == "en" and len(t) > 3]
        (CORPUS / f"{name}.meta.json").write_text(
            json.dumps(
                {
                    "bucket": bucket,
                    "english_terms": terms[:8] if bucket == "he_en_mixed" else [],
                    "source": "wispr-history",
                },
                ensure_ascii=False, indent=2,
            ),
            encoding="utf-8",
        )
        written += 1

    counts: dict[str, int] = {}
    for _, _, bucket in chosen:
        counts[bucket] = counts.get(bucket, 0) + 1
    print(f"wrote {written} entries to {CORPUS}")
    for bucket, n in sorted(counts.items()):
        print(f"  {bucket:14s} {n}")
    print(f"\naudio format: {fmt} (.{ext})")
    print("\nCheck a few .ref.txt files - they are your edited transcripts, so they should")
    print("already be accurate. Then run:  python eval/run.py")
    return written


if __name__ == "__main__":
    if not WISPR_DB.exists():
        print(f"no Wispr Flow database at {WISPR_DB}")
        sys.exit(0)
    args = sys.argv[1:]
    if "--inspect" in args or not args:
        inspect()
        if not args:
            print("\nrun with --limit N to build the corpus")
    if "--limit" in args:
        build(int(args[args.index("--limit") + 1]))
