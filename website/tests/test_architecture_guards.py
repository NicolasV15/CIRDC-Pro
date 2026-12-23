"""Executable architecture guards for the website package and pure frontend data modules."""
import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

from siftra.cli import parser as build_cli_parser
from siftra.web import agent_guidance, agent_schema

WEBSITE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = WEBSITE_ROOT.parent

FROZEN_WEBSITE_CLI_SUBCOMMANDS = frozenset(
    {
        "web",
        "author",
        "doctor",
        "db-init",
        "plan",
        "update",
        "status",
        "resume",
        "retry",
        "paper",
        "analyze",
        "mcp",
        "_worker",
    }
)


def _load_release_check():
    script = REPO_ROOT / "tools" / "check_release.py"
    if not script.is_file():
        pytest.skip("Parent repository tools/check_release.py is not present in standalone sdist")
    spec = importlib.util.spec_from_file_location("siftra_check_release", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_website_cli_adds_no_new_maintenance_entrypoints():
    cli_parser = build_cli_parser()
    subparsers = next(action for action in cli_parser._actions if getattr(action, "choices", None))
    assert set(subparsers.choices) == FROZEN_WEBSITE_CLI_SUBCOMMANDS


def test_research_skill_references_only_known_agent_v1_paths():
    spec = agent_schema.specification({"sources": {"cnki": {"enabled": True, "ensure": True}}})
    known_paths = set(spec["paths"])
    known_skill_paths = {f"/skills/siftra-research/{name}" for name in agent_guidance.FILES}
    api_doc = agent_guidance.read_guidance("references/api.md")
    mentioned = set(re.findall(r"/api/agent/v1(/[a-zA-Z0-9_{}./-]+)", api_doc))

    unknown = []
    for raw in sorted(mentioned):
        path = raw.rstrip(".,;:)`'\"")
        norm = path.replace("/ARTICLE_NUMBER", "/{number}").replace("/REQUEST_ID", "/{request_id}")
        norm = re.sub(r"/[0-9]+(?=/|$)", "/{number}", norm)
        if norm in known_paths or norm in known_skill_paths:
            continue
        unknown.append(raw)
    assert not unknown, f"references/api.md mentions unknown /api/agent/v1 paths: {unknown}"


def test_pure_frontend_data_modules_avoid_wall_clock_calls():
    web_src = WEBSITE_ROOT / "web" / "src"
    offenders = {}
    for path in sorted(web_src.glob("*Data.ts")):
        hits = re.findall(r"\bDate\.now\s*\(|\bnew\s+Date\s*\(\s*\)", path.read_text(encoding="utf-8"))
        if hits:
            offenders[path.name] = hits
    assert not offenders, f"Pure *Data.ts modules must not depend on wall-clock time: {offenders}"


def test_website_code_and_config_have_no_redaction_violations():
    if not (REPO_ROOT / ".git").exists():
        pytest.skip("Git-tracked redaction guard runs inside the unified repository checkout only")
    release_check = _load_release_check()
    listed = subprocess.run(
        [
            "git",
            "ls-files",
            "-z",
            "--",
            "website/src",
            "website/tests",
            "website/tools",
            "website/web/src",
            "website/pyproject.toml",
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode().split("\0")
    failures = []
    for rel in sorted(p for p in listed if p):
        path = REPO_ROOT / rel
        if not path.is_file() or rel.startswith("website/src/siftra/web/static/"):
            continue
        reasons = release_check.content_failures(path.read_bytes(), set(), maintenance=False)
        if reasons:
            failures.append((rel, reasons))
    assert not failures, f"Website source redaction guard failed: {failures}"
