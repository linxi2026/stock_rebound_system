"""导入入口：python scripts/run_ingest.py [--limit N] [--codes ...]"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.loaders.ingest import main  # noqa: E402

if __name__ == "__main__":
    main()
