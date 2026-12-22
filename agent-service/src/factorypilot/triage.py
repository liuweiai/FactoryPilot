from __future__ import annotations

import re

from .intent import normalize


def classify_anomaly(query: str) -> tuple[str, str]:
    """Small, testable triage policy used before expensive model/tool calls."""
    quality_tokens = (
        "良率",
        "合格率",
        "不良",
        "缺陷",
        "漏码",
        "模糊",
        "发虚",
        "偏移",
        "漂移",
        "质量",
    )
    anomaly_type = (
        "quality_yield_drop" if any(token in query for token in quality_tokens) else "equipment_anomaly"
    )
    text = normalize(query)
    # Treat the most recent yield in a transition as the current value. Other
    # percentages such as power or defect rate are not yield measurements.
    yields = re.findall(
        r"(?:(?<!不)良率|(?<!不)合格率|直通率)(?:从|由|为|仅|低于|已|目前|[:])?"
        r"(?:\d+(?:\.\d+)?%(?:下?降到|下?降至|跌至|跌到|回升至|恢复到|升至|到|变为|→|->))?"
        r"(?:下?降到|下?降至|跌至|跌到|下降为|下滑至|降为|降至|降到)?(\d+(?:\.\d+)?)%", text,
    )
    critical = any(token in text for token in ("停线", "大幅", "批量", "安全联锁"))
    severity = "critical" if critical or (yields and float(yields[-1]) <= 91) else "major"
    return anomaly_type, severity
