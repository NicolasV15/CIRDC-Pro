#!/bin/sh
set -eu
project=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
if [ -f "$project/.venv/.siftra-runtime-protected" ] || [ -f "$project/.venv/.cirdc-runtime-protected" ]; then
  printf '%s\n' 'This environment is a protected collection runtime; leave it unchanged.' \
    'Use a separate development environment; see docs/LOCAL_REMOTE_WORKFLOW.md.' >&2
  exit 2
fi
if command -v uv >/dev/null 2>&1; then
  siftra_uv=$(command -v uv)
else
  siftra_tools="${XDG_DATA_HOME:-$HOME/.local/share}/siftra/tools"
  siftra_uv="$siftra_tools/uv"
  if [ ! -x "$siftra_uv" ]; then
    siftra_installer=$(mktemp)
    trap 'rm -f "$siftra_installer"' EXIT HUP INT TERM
    curl --fail --location --silent --show-error --connect-timeout 15 --max-time 120 https://astral.sh/uv/install.sh -o "$siftra_installer"
    UV_UNMANAGED_INSTALL="$siftra_tools" sh "$siftra_installer"
  fi
fi
if [ ! -x "$project/.venv/bin/python" ]; then
  "$siftra_uv" venv --python 3.12 "$project/.venv"
fi
"$siftra_uv" pip install --python "$project/.venv/bin/python" --reinstall-package siftra "$project[dev]"
printf '%s\n' 'SIFTRA_ENVIRONMENT_READY' 'Next: sh tools/siftra --help; configure a private target, then db-check.'
