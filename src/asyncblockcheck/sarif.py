"""Project AB001 diagnostics and coverage notifications into SARIF 2.1.0."""

from pathlib import Path
from urllib.parse import quote

SCHEMA = "https://docs.oasis-open.org/sarif/sarif/v2.1.0/os/schemas/sarif-schema-2.1.0.json"


def sarif(report, root):
    root = Path(root).resolve()
    if root.is_file():
        root = root.parent
    # For CI launched at the repository root, preserve the src/ prefix.
    base = root.relative_to(Path.cwd()) if root.is_relative_to(Path.cwd()) else Path()

    def location(loc):
        uri = quote((base / loc["file"]).as_posix(), safe="/")
        region = dict(
            startLine=loc["line"],
            startColumn=loc["column"],
            endLine=loc["end_line"],
            endColumn=loc["end_column"],
        )
        return {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": region}}

    results = []
    for d in report["diagnostics"]:
        steps = []
        for e in d["trace"]:
            step = location(e["location"])
            step["message"] = {
                "text": f"{e['caller']} → {e['callee']} ({e['kind']}, {e['provenance']})"
            }
            steps.append({"location": step})
        results.append(
            {
                "ruleId": "AB001",
                "ruleIndex": 0,
                "level": "warning",
                "message": {"text": f"{d['entry']} → {d['api']}  {d['message']}。{d['hint']}"},
                "locations": [location(d["location"])],
                "codeFlows": [{"threadFlows": [{"locations": steps}]}],
                "properties": {
                    "entry": d["entry"],
                    "api": d["api"],
                    "anchor": d["anchor"],
                    "verification": d["verification"]["status"],
                },
            }
        )
    notes = []
    for g in report["coverage_gaps"]:
        note = {
            "level": "warning",
            "message": {"text": f"{g['entry'] or '*'} [{g['kind']}] {g['detail']}"},
        }
        if g["location"]:
            note["locations"] = [location(g["location"])]
        notes.append(note)
    driver = {
        "name": "AsyncBlockCheck",
        "rules": [
            {
                "id": "AB001",
                "name": "BlockingCallInEventLoop",
                "shortDescription": {"text": "Blocking API reachable on the event loop"},
            }
        ],
    }
    run = {
        "tool": {"driver": driver},
        "columnKind": "unicodeCodePoints",
        "results": results,
        "invocations": [{"executionSuccessful": True, "toolExecutionNotifications": notes}],
        "properties": {"coverage": report["status"], "policyDigest": report["policy_digest"]},
    }
    if "incremental" in report:
        run["properties"]["incremental"] = report["incremental"]
    return {"$schema": SCHEMA, "version": "2.1.0", "runs": [run]}
