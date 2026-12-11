"""Entry point with no console window (.pyw). Use `python -m diktate --console` to debug."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from diktate.app import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
