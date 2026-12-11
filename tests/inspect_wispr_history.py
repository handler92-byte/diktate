"""Read-only survey of Wispr Flow's History table.

Looking for what is actually reusable. Deliberately prints aggregates and short fragments
only - this is the user's personal dictation history, not something to dump wholesale.
"""

import os
import sqlite3
import sys
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

db = Path(os.environ["APPDATA"]) / "Wispr Flow" / "flow.sqlite"
if not db.exists():
    print(f"not found: {db}")
    sys.exit(0)

conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
try:
    cols = {r[1]: r[2] for r in conn.execute("PRAGMA table_info(History)")}
    print(f"History columns: {len(cols)}")

    n = conn.execute("SELECT COUNT(*) FROM History").fetchone()[0]
    print(f"rows: {n}\n")

    def count(expr):
        try:
            return conn.execute(f"SELECT COUNT(*) FROM History WHERE {expr}").fetchone()[0]
        except sqlite3.Error as exc:
            return f"n/a ({exc})"

    print("--- what is populated ---")
    for col in ("audio", "opusChunks", "asrText", "formattedText", "editedText",
                "screenshot", "textboxContents", "axText", "pastedText",
                "detectedLanguage", "numWordsCorrected", "editDistanceToDictated"):
        if col in cols:
            print(f"  {col:24s} non-null: {count(f'{col} IS NOT NULL')}")

    print("\n--- the valuable signal: user edits ---")
    edited = count("editedText IS NOT NULL AND TRIM(editedText) <> '' "
                   "AND editedText <> formattedText")
    print(f"  rows where the user edited the result: {edited}")
    corrected = count("numWordsCorrected > 0")
    print(f"  rows with numWordsCorrected > 0:       {corrected}")

    print("\n--- languages ---")
    try:
        for lang, c in conn.execute(
            "SELECT detectedLanguage, COUNT(*) FROM History "
            "GROUP BY detectedLanguage ORDER BY 2 DESC"
        ):
            print(f"  {lang or '(none)'}: {c}")
    except sqlite3.Error as exc:
        print(f"  n/a: {exc}")

    print("\n--- transcript volume (text only) ---")
    row = conn.execute(
        "SELECT SUM(LENGTH(COALESCE(formattedText,''))), "
        "AVG(LENGTH(COALESCE(formattedText,''))) FROM History"
    ).fetchone()
    print(f"  total characters: {row[0] or 0:,}")
    print(f"  average per dictation: {row[1] or 0:.0f}")

    print("\n--- audio storage ---")
    row = conn.execute(
        "SELECT SUM(LENGTH(audio)), COUNT(audio) FROM History WHERE audio IS NOT NULL"
    ).fetchone()
    print(f"  {(row[0] or 0) / 1e6:.0f} MB across {row[1] or 0} recordings")

    print("\n--- sample edit pairs (first 40 chars, for shape only) ---")
    try:
        rows = conn.execute(
            "SELECT asrText, editedText FROM History "
            "WHERE editedText IS NOT NULL AND TRIM(editedText) <> '' "
            "AND editedText <> asrText LIMIT 5"
        ).fetchall()
        if not rows:
            print("  none")
        for a, e in rows:
            print(f"  asr : {(a or '')[:40]!r}")
            print(f"  edit: {(e or '')[:40]!r}")
    except sqlite3.Error as exc:
        print(f"  n/a: {exc}")
finally:
    conn.close()
