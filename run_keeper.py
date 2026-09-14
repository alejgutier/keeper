"""Inicio directo de Keeper desde su codigo fuente."""

from pathlib import Path
import sys


SOURCE_DIR = Path(__file__).resolve().parent / "src"
if str(SOURCE_DIR) not in sys.path:
    sys.path.insert(0, str(SOURCE_DIR))

if __name__ == "__main__":
    from keeper_app.main import main  # noqa: E402

    raise SystemExit(main())
