"""Self-contained, offline report. Findings are data, never markup."""

import json
from pathlib import Path


def html_report(report):
    template = Path(__file__).with_name("report.html").read_text(encoding="utf-8")
    payload = json.dumps(report, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    # Inert script blocks are still terminated by HTML's script end token.
    return template.replace("__REPORT_DATA__", payload.replace("<", "\\u003c"))
