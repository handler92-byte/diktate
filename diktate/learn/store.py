"""SQLite history.

Audio is NOT retained by default. Wispr Flow's database on this machine had grown to 542 MB
of which 396 MB was raw recordings of the user's voice, uploaded to their servers. Here the
audio blob column exists but stays empty unless `storage.keep_audio` is turned on.

The latency columns are the point of this table: "is this actually as fast as Wispr Flow?"
should be a query, not a feeling.
"""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from ..util import logging as log

_log = log.get("store")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dictation (
  id                INTEGER PRIMARY KEY,
  ts_utc            TEXT NOT NULL,
  app_exe           TEXT,
  app_title         TEXT,
  provider          TEXT,
  model             TEXT,
  asr_text          TEXT,
  formatted_text    TEXT,
  injected_text     TEXT,
  detected_lang     TEXT,
  hebrew_ratio      REAL,
  confidence        REAL,
  audio_ms          INTEGER,
  latency_asr_ms    INTEGER,
  latency_llm_ms    INTEGER,
  latency_total_ms  INTEGER,
  inject_strategy   TEXT,
  inject_ok         INTEGER,
  audio_path        TEXT
);
CREATE INDEX IF NOT EXISTS idx_dictation_ts ON dictation(ts_utc);

CREATE TABLE IF NOT EXISTS correction (
  id            INTEGER PRIMARY KEY,
  dictation_id  INTEGER REFERENCES dictation(id),
  observed      TEXT NOT NULL,
  corrected     TEXT NOT NULL,
  context       TEXT,
  lang          TEXT,
  source        TEXT,
  confidence    REAL,
  applied       INTEGER DEFAULT 0,
  ts_utc        TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_correction_pair ON correction(observed, corrected);

CREATE TABLE IF NOT EXISTS app_stat (
  app_exe     TEXT PRIMARY KEY,
  paste_ok    INTEGER DEFAULT 0,
  paste_fail  INTEGER DEFAULT 0,
  type_ok     INTEGER DEFAULT 0,
  type_fail   INTEGER DEFAULT 0
);
"""


@dataclass
class DictationRecord:
    id: int
    ts_utc: str
    app_exe: str
    asr_text: str
    formatted_text: str
    injected_text: str
    latency_total_ms: int


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -- writes -------------------------------------------------------------

    def add_dictation(self, **fields) -> int:
        cols = [
            "ts_utc", "app_exe", "app_title", "provider", "model", "asr_text",
            "formatted_text", "injected_text", "detected_lang", "hebrew_ratio",
            "confidence", "audio_ms", "latency_asr_ms", "latency_llm_ms",
            "latency_total_ms", "inject_strategy", "inject_ok", "audio_path",
        ]
        values = [fields.get(c) for c in cols]
        values[0] = fields.get("ts_utc") or _now()
        placeholders = ", ".join("?" * len(cols))
        with self._lock:
            cur = self._conn.execute(
                f"INSERT INTO dictation ({', '.join(cols)}) VALUES ({placeholders})", values
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def add_correction(
        self,
        observed: str,
        corrected: str,
        dictation_id: int | None = None,
        context: str = "",
        lang: str = "",
        source: str = "fix_flow",
        confidence: float = 1.0,
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO correction "
                "(dictation_id, observed, corrected, context, lang, source, confidence, ts_utc) "
                "VALUES (?,?,?,?,?,?,?,?)",
                (dictation_id, observed, corrected, context, lang, source, confidence, _now()),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def record_injection(self, app_exe: str, strategy: str, ok: bool) -> None:
        if not app_exe:
            return
        col = f"{strategy}_{'ok' if ok else 'fail'}"
        if col not in ("paste_ok", "paste_fail", "type_ok", "type_fail"):
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO app_stat (app_exe) VALUES (?) ON CONFLICT(app_exe) DO NOTHING",
                (app_exe,),
            )
            self._conn.execute(
                f"UPDATE app_stat SET {col} = {col} + 1 WHERE app_exe = ?", (app_exe,)
            )
            self._conn.commit()

    # -- reads --------------------------------------------------------------

    def last_dictation(self) -> DictationRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, ts_utc, app_exe, asr_text, formatted_text, injected_text, "
                "latency_total_ms FROM dictation ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        return DictationRecord(
            id=row["id"],
            ts_utc=row["ts_utc"],
            app_exe=row["app_exe"] or "",
            asr_text=row["asr_text"] or "",
            formatted_text=row["formatted_text"] or "",
            injected_text=row["injected_text"] or "",
            latency_total_ms=row["latency_total_ms"] or 0,
        )

    def recent(self, limit: int = 20) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM dictation ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()

    def correction_counts(self) -> list[tuple[str, str, int]]:
        """Correction pairs seen more than once - candidates for glossary promotion."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT observed, corrected, COUNT(*) AS n FROM correction "
                "WHERE applied = 0 GROUP BY LOWER(observed), LOWER(corrected) ORDER BY n DESC"
            ).fetchall()
        return [(r["observed"], r["corrected"], r["n"]) for r in rows]

    def mark_applied(self, observed: str, corrected: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE correction SET applied = 1 "
                "WHERE LOWER(observed) = LOWER(?) AND LOWER(corrected) = LOWER(?)",
                (observed, corrected),
            )
            self._conn.commit()

    def latency_percentiles(self, days: int = 7) -> dict[str, float]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT latency_total_ms FROM dictation "
                "WHERE ts_utc >= ? AND latency_total_ms IS NOT NULL ORDER BY latency_total_ms",
                (cutoff,),
            ).fetchall()
        values = [r[0] for r in rows]
        if not values:
            return {}

        def pct(p: float) -> float:
            idx = min(len(values) - 1, max(0, int(round(p * (len(values) - 1)))))
            return float(values[idx])

        return {"n": len(values), "p50": pct(0.5), "p90": pct(0.9), "p99": pct(0.99)}

    def purge_old(self, keep_days: int) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat(timespec="seconds")
        with self._lock:
            cur = self._conn.execute("DELETE FROM dictation WHERE ts_utc < ?", (cutoff,))
            self._conn.commit()
        return cur.rowcount
