#!/usr/bin/env python3
"""Event finder - entry point. See `python run.py --help` and README.md.

    python run.py                 find events and deliver them
    python run.py --dry-run       print the digest, send nothing, remember nothing
    python run.py doctor          check your setup
"""
import sys

from eventfinder.cli import main

if __name__ == "__main__":
    sys.exit(main())
