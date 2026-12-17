"""Compare only structured evidence from compatible scan reports."""

import re
from math import isfinite
from collections import defaultdict

from .report import FULL, PARTIAL

CLASSES = (
    "persistent",
    "introduced",
    "offload_observed",
    "no_longer_reported",
    "inconclusive",
    "ambiguous",
)
COORDS = ("file", "line", "column", "end_line", "end_column")


def require(condition):
    if not condition:
        raise ValueError("invalid scan report")


def hash_ok(s):
    return isinstance(s, str) and re.fullmatch("[0-9a-f]{64}", s)


def location(loc):
    require(isinstance(loc, dict) and isinstance(loc["file"], str) and loc["file"])
    require(all(type(loc[k]) is int and loc[k] >= 1 for k in COORDS[1:]))
    require((loc["line"], loc["column"]) <= (loc["end_line"], loc["end_column"]))
    return tuple(loc[k] for k in COORDS)


def trace(items, witness=False):
    require(isinstance(items, list))
    for e in items:
        branch = witness and e["kind"] in ("branch_true", "branch_false")
        require(branch or e["kind"] in ("call", "await", "schedule", "offload", "run_loop"))
        require(
            isinstance(e["caller"], str)
            and (e["callee"] is None if branch else isinstance(e["callee"], str))
        )
        require(e["provenance"] in ("source", "user_contract", "builtin_model"))
        location(e["location"])


def validate(r):
    require(r["schema"] == "asyncblockcheck.scan" and hash_ok(r["policy_digest"]))
    entries = r["entries"]
    require(r["entry_mode"] in ("explicit", "inferred") and isinstance(entries, list) and entries)
    require(
        all(isinstance(k, str) and ":" in k for k in entries) and entries == sorted(set(entries))
    )
    require(isinstance(r["entry_status"], dict) and r["entry_status"].keys() == set(entries))
    require(isinstance(r["stats"], dict) and isinstance(r["limits"], dict))
    for k in ("files", "entries", "contexts", "elapsed_ms"):
        require(
            type(r["stats"][k]) in (int, float) and isfinite(r["stats"][k]) and r["stats"][k] >= 0
        )
    require(
        r["stats"]["entries"] == len(entries)
        and r["limits"]
        and all(type(x) is int and x > 0 for x in r["limits"].values())
    )
    for k in ("coverage_gaps", "diagnostics", "observations"):
        require(isinstance(r[k], list))
    affected = set()
    for g in r["coverage_gaps"]:
        require(g["entry"] in entries or g["entry"] is None)
        require(isinstance(g["kind"], str) and isinstance(g["detail"], str))
        affected.add(g["entry"])
        if g["location"] is not None:
            location(g["location"])
    for name, status in r["entry_status"].items():
        require(status in (FULL, PARTIAL) and (name not in affected or status == PARTIAL))
    require(r["status"] == (PARTIAL if affected or PARTIAL in r["entry_status"].values() else FULL))
    loops = set()
    alerts = set()
    for bucket in ("observations", "diagnostics"):
        seen = set()
        for o in r[bucket]:
            require(o["entry"] in entries and hash_ok(o["anchor"]) and isinstance(o["api"], str))
            require(o["context"] in ("LOOP", "SYNC", "WORKER"))
            trace(o["trace"])
            require(o["trace"] and o["trace"][-1]["callee"] == o["api"])
            require(
                o["trace"][0]["caller"] == o["entry"]
                and o["trace"][-1]["location"] == o["location"]
            )
            require(all(a["callee"] == b["caller"] for a, b in zip(o["trace"], o["trace"][1:])))
            key = (o["entry"], o["anchor"], o["api"], location(o["location"]))
            identity = (o["entry"], o["context"], o["api"], key[-1])
            require(identity not in seen)
            seen.add(identity)
            if bucket == "observations":
                if o["context"] == "LOOP":
                    loops.add(key)
            else:
                require(
                    o["context"] == "LOOP"
                    and o["rule"] == "AB001"
                    and isinstance(o["message"], str)
                )
                alerts.add(key)
                v = o["verification"]
                require(
                    v["status"]
                    in ("not_run", "inconclusive", "checked_paths_unsat", "model_witness")
                )
                require(
                    isinstance(v["reasons"], list)
                    and type(v["checked_paths"]) is int
                    and v["checked_paths"] >= 0
                )
                require(v["input_contract"] is None or isinstance(v["input_contract"], dict))
                trace(v["witness_trace"], True)
                if v["status"] == "model_witness":
                    require(isinstance(v["inputs"], dict) and v["witness_trace"])
                    require(
                        v["witness_trace"][-1]["location"] == o["location"]
                        and v["witness_trace"][-1]["callee"] == o["api"]
                        and v["checked_paths"] > 0
                    )
                else:
                    require(v["inputs"] is None and not v["witness_trace"])
    require(loops == alerts)


def index(r):
    rows = defaultdict(list)
    for o in r["observations"]:
        rows[o["entry"], o["anchor"]].append(o)
    return rows


def complete(r, entry):
    return r["entry_status"][entry] == FULL and not any(
        g["entry"] is None for g in r["coverage_gaps"]
    )


def compare(before, after):
    if any(isinstance(r, dict) and "incremental" in r for r in (before, after)):
        raise ValueError("compare requires two full scans without --since")
    try:
        validate(before)
        validate(after)
    except (KeyError, TypeError, IndexError, AttributeError) as exc:
        raise ValueError(f"invalid scan report: {exc}") from exc
    for k in ("entries", "entry_mode", "policy_digest"):
        if before[k] != after[k]:
            raise ValueError(f"incompatible {k}")
    notes = []
    if before["limits"] != after["limits"]:
        notes.append("analysis budgets differ")
    left, right = index(before), index(after)
    counts = dict.fromkeys(CLASSES, 0)
    changes = []
    for key in sorted(left.keys() | right.keys()):
        entry, anchor = key
        a, b = left[key], right[key]
        require(len({o["api"] for o in a + b}) == 1)
        old, new = [any(o["context"] == "LOOP" for o in side) for side in (a, b)]
        if not (old or new):
            continue
        locs = [sorted({location(o["location"]) for o in side}) for side in (a, b)]
        evidence = []
        if any(len(ls) > 1 for ls in locs):
            cls = "ambiguous"
        elif old and new:
            cls = "persistent"
        elif not complete(before, entry):
            cls = "inconclusive"
        elif new:
            cls = "introduced"
        elif not complete(after, entry):
            cls = "inconclusive"
        else:
            cls = "no_longer_reported"
            for o in b:
                transfers = [e for e in o["trace"] if e["kind"] in ("offload", "run_loop")]
                if (
                    o["context"] == "WORKER"
                    and transfers
                    and transfers[-1]["kind"] == "offload"
                    and transfers[-1]["provenance"] in ("user_contract", "builtin_model")
                ):
                    cls = "offload_observed"
                    evidence = o["trace"]
        detail = (a or b)[0]["api"]
        if evidence:
            detail += " via " + ", ".join(
                e["provenance"] for e in evidence if e["kind"] == "offload"
            )
        counts[cls] += 1
        first, second = [[dict(zip(COORDS, loc)) for loc in side] for side in locs]
        changes.append(
            dict(
                entry=entry,
                anchor=anchor,
                classification=cls,
                before_locations=first,
                after_locations=second,
                detail=detail,
                offload_trace=evidence,
            )
        )
    partial = counts["ambiguous"] or PARTIAL in (before["status"], after["status"])
    return dict(
        schema="asyncblockcheck.compare",
        status=PARTIAL if partial else FULL,
        changes=changes,
        counts=counts,
        notes=notes,
    )
