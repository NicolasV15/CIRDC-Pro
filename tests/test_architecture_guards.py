"""Executable architecture guards for the root metadata maintenance package."""
import ast
import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

from siftra.schema_ddl import SCHEMA

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 fallback
    try:
        import tomli as tomllib
    except ModuleNotFoundError:
        tomllib = None

ROOT = Path(__file__).resolve().parents[1]


def _load_release_check():
    script = ROOT / "tools" / "check_release.py"
    if not script.is_file():
        pytest.skip("Repository tools/check_release.py is not present outside a git checkout")
    spec = importlib.util.spec_from_file_location("siftra_check_release", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _normalize_sql(sql: str) -> str:
    cleaned = re.sub(r"--[^\n]*", "", sql)
    cleaned = re.sub(r"\bIF\s+NOT\s+EXISTS\b", "", cleaned, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip().rstrip(";").lower()


def _project_dependencies(pyproject_text: str) -> list[str]:
    if tomllib is not None:
        return list(tomllib.loads(pyproject_text)["project"]["dependencies"])
    match = re.search(r"^\s*dependencies\s*=\s*(\[[^\]]*\])", pyproject_text, flags=re.MULTILINE)
    assert match, "Unable to parse project.dependencies from pyproject.toml"
    return list(ast.literal_eval(match.group(1)))


def test_schema_sql_matches_schema_ddl():
    raw = (ROOT / "database" / "schema.sql").read_text(encoding="utf-8")
    file_stmts = [_normalize_sql(s) for s in raw.split(";") if _normalize_sql(s)]
    code_stmts = [_normalize_sql(s) for s in SCHEMA]
    assert file_stmts == code_stmts, "database/schema.sql drifted from src/siftra/schema_ddl.py"


def test_root_package_stays_isolated_from_website_dependencies():
    assert not (ROOT / "src" / "siftra" / "web").exists()
    deps = " ".join(_project_dependencies((ROOT / "pyproject.toml").read_text(encoding="utf-8"))).lower()
    for forbidden in ("starlette", "uvicorn", "argon2"):
        assert forbidden not in deps


def test_root_code_and_config_have_no_redaction_violations():
    if not (ROOT / ".git").exists():
        pytest.skip("Git-tracked redaction guard runs inside a repository checkout only")
    release_check = _load_release_check()
    listed = subprocess.run(
        [
            "git",
            "ls-files",
            "-z",
            "--",
            "src",
            "tests",
            "tools",
            "database",
            "pyproject.toml",
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode().split("\0")
    failures = []
    for rel in sorted(p for p in listed if p):
        path = ROOT / rel
        if not path.is_file():
            continue
        reasons = release_check.content_failures(path.read_bytes(), set(), maintenance=True)
        if reasons:
            failures.append((rel, reasons))
    assert not failures, f"Root source redaction guard failed: {failures}"


def test_public_source_contains_no_ieee_web_scraping_endpoints():
    forbidden_patterns = (
        re.compile(r"/rest/(?:publication|search|author|document)"),
        re.compile(r"xplGlobal\\?\.document\\?\.metadata"),
        re.compile(r"search/searchresult\.jsp"),
        re.compile(r"request\(\s*['\"]GET['\"]\s*,\s*['\"]/document/"),
    )
    offenders = []
    for base in (ROOT / "src", ROOT / "website" / "src"):
        for path in sorted(base.rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            for pattern in forbidden_patterns:
                if pattern.search(text):
                    offenders.append((str(path.relative_to(ROOT)), pattern.pattern))
    assert not offenders, f"Public source must not contain IEEE web scraping endpoints: {offenders}"
