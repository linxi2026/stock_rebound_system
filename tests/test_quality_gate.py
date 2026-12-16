"""质量关卡测试：BLOCKER 未过必须阻断（规范：数据未验收不得出结论）。"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from data.quality.checks import BLOCKER, WARN, summarize


def _r(sev, passed, name="x"):
    return {"check_name": name, "severity": sev, "metric_value": 1, "threshold": 1,
            "passed": passed, "detail": ""}


def test_blocker_fail_blocks():
    ok, msg = summarize([_r(BLOCKER, True), _r(BLOCKER, False)])
    assert ok is False
    assert "BLOCKED" in msg


def test_warn_only_passes():
    ok, msg = summarize([_r(BLOCKER, True), _r(WARN, False)])
    assert ok is True
    assert "警告" in msg


def test_all_pass():
    ok, msg = summarize([_r(BLOCKER, True), _r(WARN, True)])
    assert ok is True and "全部" in msg
