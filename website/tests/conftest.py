"""Enforce active-worktree website package resolution before running website tests."""
from pathlib import Path
import cirdc

WEBSITE_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SRC = (WEBSITE_ROOT / "src" / "cirdc").resolve()


def pytest_configure():
    loaded = Path(cirdc.__file__).resolve()
    if not loaded.is_relative_to(EXPECTED_SRC):
        raise RuntimeError(
            f"Imported cirdc from {loaded}, expected inside {EXPECTED_SRC}. "
            "Prepend PYTHONPATH=website/src or use website/.venv-dev."
        )
