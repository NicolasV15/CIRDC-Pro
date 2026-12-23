"""Compatibility entry: use the structured siftra command for new workflows."""
import sys
from siftra.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["update", "--stage", 'enrich', *sys.argv[1:]]))
