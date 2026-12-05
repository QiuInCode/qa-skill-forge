"""Allow running `python3 -m qsf`."""

from qsf.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
