"""Render the handoff HTML to PDF using the copy of Edge already on this machine.

The source file is an artifact fragment - no doctype, no <head> - so it is wrapped here
with a proper document shell. Two details matter: an explicit UTF-8 charset, without which
the Hebrew examples render as mojibake from a file:// URL, and pinning the light theme, so
the PDF does not come out dark if the OS happens to be.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
]

PRINT_CSS = """
<style>
  @page { size: A4; margin: 17mm 15mm 16mm; }

  html { background: #fff; }
  body {
    background: #fff !important;
    padding: 0 !important;
    font-size: 10.6pt;
    line-height: 1.5;
  }
  .wrap { max-width: none; }

  /* Keep related material on one page. */
  h2, h3 { break-after: avoid; page-break-after: avoid; }
  h2 { margin-top: 1.6rem; padding-top: .9rem; }
  tr, .metric, .stage, .panel, .flag { break-inside: avoid; page-break-inside: avoid; }
  table { break-inside: auto; }
  thead { display: table-header-group; }

  /* The masthead should not eat a whole page on its own. */
  .mast { padding-top: 0; margin-bottom: 1.6rem; }
  h1 { font-size: 30pt; }
  .standfirst { font-size: 12pt; }

  /* Comparison tables need to fit the page rather than scroll. */
  .scroll { overflow: visible !important; }
  table, table.vs { min-width: 0 !important; width: 100% !important; }
  table.vs td, table.vs th { padding-left: .5rem; padding-right: .5rem; }
  td, th { font-size: 9.4pt; }

  .metrics { grid-template-columns: repeat(5, 1fr); }
  .metric .v { font-size: 15pt; }

  a { text-decoration: none; }
  code { background: #EDF3F2; }
</style>
"""


def find_browser() -> Path | None:
    for path in EDGE_CANDIDATES:
        if path.exists():
            return path
    return None


def build(src: Path, out_pdf: Path) -> int:
    browser = find_browser()
    if browser is None:
        print("No Edge or Chrome found to render with.", file=sys.stderr)
        return 1

    html = src.read_text(encoding="utf-8")
    # data-theme pins the light palette; the stylesheet's [data-theme] rules outrank the
    # prefers-color-scheme media query, so this holds regardless of the OS setting.
    document = (
        '<!DOCTYPE html>\n<html lang="en" data-theme="light">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"{html}\n{PRINT_CSS}\n</head>\n<body>\n</body>\n</html>"
    )
    # The fragment carries its own <title> and <style>; everything else is body content,
    # which browsers hoist out of <head> automatically.
    document = document.replace("</head>\n<body>\n</body>", "</head>\n<body>")
    document += ""

    staged = out_pdf.with_suffix(".print.html")
    staged.write_text(document, encoding="utf-8")

    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    if out_pdf.exists():
        out_pdf.unlink()

    cmd = [
        str(browser),
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-pdf-header-footer",
        "--run-all-compositor-stages-before-draw",
        "--virtual-time-budget=8000",
        f"--print-to-pdf={out_pdf}",
        staged.as_uri(),
    ]
    print(f"rendering with {browser.name}...")
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=180)

    if not out_pdf.exists():
        print("failed to produce a PDF", file=sys.stderr)
        print(result.stdout[-1500:], file=sys.stderr)
        print(result.stderr[-1500:], file=sys.stderr)
        return 1

    print(f"wrote {out_pdf}  ({out_pdf.stat().st_size / 1024:.0f} KB)")
    staged.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    source = Path(sys.argv[1])
    target = Path(sys.argv[2])
    sys.exit(build(source, target))
