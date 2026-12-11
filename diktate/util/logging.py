"""Rotating file logging, plus optional redaction of transcript text."""

from __future__ import annotations

import logging
import logging.handlers
import sys
from pathlib import Path

_CONFIGURED = False


def setup(log_dir: Path, level: str = "INFO", console: bool = False) -> logging.Logger:
    global _CONFIGURED
    root = logging.getLogger("diktate")
    if _CONFIGURED:
        return root

    log_dir.mkdir(parents=True, exist_ok=True)
    root.setLevel(getattr(logging, level.upper(), logging.INFO))
    root.propagate = False

    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s %(name)-22s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    fh = logging.handlers.RotatingFileHandler(
        log_dir / "diktate.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    root.addHandler(fh)

    if console:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        root.addHandler(sh)

    _CONFIGURED = True
    return root


def get(name: str) -> logging.Logger:
    return logging.getLogger(f"diktate.{name}")
