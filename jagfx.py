#!/usr/bin/env python3
"""Launcher so the tool can be run as `python3 jagfx.py ...` from anywhere."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from jagfx.cli import main

if __name__ == "__main__":
    sys.exit(main())
