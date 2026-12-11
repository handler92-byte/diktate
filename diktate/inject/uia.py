"""Select previously typed text through UI Automation (see uia_select.ps1).

Runs in Windows PowerShell, which ships the .NET UI Automation client, so no extra Python
package is needed. Takes roughly a second, so it is a fallback, not the first choice.
"""

from __future__ import annotations

import base64
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from ..util import logging as log

_log = log.get("inject.uia")
_SCRIPT = Path(__file__).with_name("uia_select.ps1")
_NO_WINDOW = 0x08000000


@dataclass
class UiaSelection:
    ok: bool
    selected: str = ""
    focus_before: str = ""
    reason: str = ""


def select_text(hwnd: int, text: str, timeout_s: float = 8.0) -> UiaSelection:
    """Focus the text box in `hwnd` that ends with `text`, and select that text."""
    try:
        proc = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", str(_SCRIPT), "-Hwnd", str(int(hwnd))],
            input=base64.b64encode(text.encode("utf-8")).decode("ascii"),
            capture_output=True, text=True, timeout=timeout_s, creationflags=_NO_WINDOW,
        )
        line = (proc.stdout or "").strip().splitlines()[-1:] or [""]
        data = json.loads(line[0]) if line[0] else {}
        if not data:
            return UiaSelection(False, reason=f"no answer ({(proc.stderr or '').strip()[:120]})")
        return UiaSelection(
            bool(data.get("ok")),
            base64.b64decode(data.get("selected_b64") or "").decode("utf-8", "replace"),
            data.get("focus_before") or "", data.get("reason") or "",
        )
    except subprocess.TimeoutExpired:
        return UiaSelection(False, reason="timed out")
    except Exception as exc:          # never let the fallback take the correction down
        return UiaSelection(False, reason=f"{type(exc).__name__}: {exc}")
