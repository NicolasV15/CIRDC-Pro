"""Compatibility entry: use the structured siftra command for new workflows."""
import sys
from siftra.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["update", "--stage", 'metadata', *sys.argv[1:]]))
