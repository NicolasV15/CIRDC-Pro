#!/bin/sh
# Fast mechanical guards (<10s): worktree import checks, architecture guards, ruff fatal baseline, TS typecheck.
set -eu
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
common_root=$project
if git_common=$(git -C "$project" rev-parse --path-format=absolute --git-common-dir 2>/dev/null); then
  common_root=$(dirname -- "$git_common")
fi

pick_exec() {
  for cand in "$@"; do
    if [ -n "$cand" ] && [ -x "$cand" ]; then
      printf '%s\n' "$cand"
      return 0
    fi
  done
  return 1
}

root_py=$(pick_exec "${SIFTRA_ROOT_PYTHON:-}" "${CIRDC_ROOT_PYTHON:-}" "$project/.venv/bin/python" "$common_root/.venv/bin/python") \
  || { printf '%s\n' 'Missing root Python interpreter (set SIFTRA_ROOT_PYTHON or run sh tools/setup.sh).' >&2; exit 2; }
root_ruff=$(pick_exec "${SIFTRA_ROOT_RUFF:-}" "${CIRDC_ROOT_RUFF:-}" "$project/.venv/bin/ruff" "$common_root/.venv/bin/ruff" "$(command -v ruff 2>/dev/null || true)") \
  || { printf '%s\n' 'Missing ruff executable (set SIFTRA_ROOT_RUFF or install dev extras).' >&2; exit 2; }
web_py=$(pick_exec "${SIFTRA_WEB_PYTHON:-}" "${CIRDC_WEB_PYTHON:-}" "$project/website/.venv-dev/bin/python" "$common_root/website/.venv-dev/bin/python" || true)

PYTHONPATH="$project/src" "$root_py" -m pytest -q \
  "$project/tests/test_architecture_guards.py" \
  "$project/tests/test_release_check.py"

"$root_ruff" check --select E9,F63,F7,F82 "$project/src" "$project/tests" "$project/tools"

if [ -n "$web_py" ]; then
  PYTHONPATH="$project/website/src" "$web_py" -m pytest -q \
    "$project/website/tests/test_architecture_guards.py"
  "$root_ruff" check --select E9,F63,F7,F82 "$project/website/src" "$project/website/tests" "$project/website/tools"
fi

if [ -d "$project/website/web/node_modules" ]; then
  npm --prefix "$project/website/web" run typecheck
fi
