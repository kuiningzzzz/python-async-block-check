import json
from pathlib import Path
import re
import subprocess

from asyncblockcheck.html_report import html_report

ROOT = Path(__file__).resolve().parents[2]


def page(*args, code):
    process = subprocess.run(
        ["asyncblockcheck", *args, "--format", "html"], capture_output=True, encoding="utf8"
    )
    assert process.returncode == code, process.stderr
    document = process.stdout
    assert "Content-Security-Policy" in document and "<script src" not in document
    return json.loads(
        re.search(r'<script id="payload" type="application/json">(.*?)</script>', document).group(1)
    )


def test_graph():
    r = page("scan", ROOT / "examples/framework", "--frameworks", "--entry", "app:items", code=1)
    edges = r["call_graph"]["app:items"]
    assert {e["context"] for e in edges if e.get("blocking")} == {"LOOP", "WORKER"}
    assert r["routes"]["app:items"][0]["path"] == "/items"


def test_compare():
    folder = ROOT / "docs/results"
    r = page("compare", folder / "before.json", folder / "fixed.json", code=0)
    assert r["changes"][0]["classification"] == "offload_observed"
    assert [s["observations"][0]["context"] for s in r["sides"]] == ["LOOP", "WORKER"]


def test_script_escaping():
    sample = "</script><script>window.X=1</script>"
    document = html_report({"text": sample})
    assert sample not in document
    assert document.count("</script>") == 2
    assert "innerHTML" not in document
