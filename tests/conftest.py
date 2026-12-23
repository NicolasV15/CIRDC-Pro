"""Enforce active-worktree package resolution before running root tests."""
from pathlib import Path
import siftra

REPO_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_SRC = (REPO_ROOT / "src" / "siftra").resolve()


def pytest_configure():
    loaded = Path(siftra.__file__).resolve()
    if not loaded.is_relative_to(EXPECTED_SRC):
        raise RuntimeError(
            f"Imported siftra from {loaded}, expected inside {EXPECTED_SRC}. "
            "Prepend PYTHONPATH=src when reusing another checkout's .venv."
        )
