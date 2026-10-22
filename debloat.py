#!/usr/bin/env python3
"""Simple entry point: verify, root and debloat one supported Samsung Frame."""

import sys

from frame_debloat.cli import main


if __name__ == "__main__":
    raise SystemExit(main(["install", *sys.argv[1:]]))
