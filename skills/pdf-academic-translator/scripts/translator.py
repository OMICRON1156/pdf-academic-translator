#!/usr/bin/env python3
"""Thin CLI launcher for pdf-academic-translator Antigravity plugin."""

from __future__ import annotations

import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[3]
SRC_DIR = PLUGIN_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from pdf_translator.cli import main

if __name__ == "__main__":
    main()
