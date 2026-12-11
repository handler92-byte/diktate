# Setting Diktate up on a new machine

1. **Python 3.12+** — `winget install Python.Python.3.12` (or python.org).
2. **Get the code** — `git clone` this repository into a local folder such as
   `%USERPROFILE%\dev\diktate`. Do **not** put it inside OneDrive: the sync
   client fights the virtual environment and the SQLite history database.
3. **API keys** — create keys at [console.soniox.com](https://console.soniox.com)
   and [console.anthropic.com](https://console.anthropic.com), then in PowerShell:
   `setx SONIOX_API_KEY "..."` and `setx ANTHROPIC_API_KEY "..."`.
   Use fresh keys per machine so spend is attributable and one machine can be
   revoked without touching the other.
4. **Run `setup.bat`** from the repository folder. It creates the virtual
   environment, installs dependencies, copies your settings and vocabulary from
   `OneDrive\Diktate-Setup\` if present, verifies everything with `--check`,
   installs the login shortcut, and starts Diktate.

Data lives in `%USERPROFILE%\.diktate` on each machine (deliberately not synced:
the history file is a live SQLite database, and letting OneDrive sync one of
those between two machines corrupts it). To carry vocabulary across machines,
copy `glossary.jsonl` through `OneDrive\Diktate-Setup\` — `setup.bat` picks it
up on first run only.

Daily commands: `python -m diktate --check | --cost | --restart | --devices`.
