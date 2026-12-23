import sys
from siftra.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["analyze", 'citations', *sys.argv[1:]]))
