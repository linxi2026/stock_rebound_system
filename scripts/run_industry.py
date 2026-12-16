"""行业加载入口：python scripts/run_industry.py"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.loaders.load_industry import main  # noqa: E402

if __name__ == "__main__":
    main()
