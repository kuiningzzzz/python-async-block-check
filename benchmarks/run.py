"""Reproduce small-case metrics, pinned package review, demos and the isolated replay."""

import ast
import json
import platform
from statistics import median
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from importlib.metadata import distribution, version
from pathlib import Path

from asyncblockcheck.models import Policy
from asyncblockcheck.report import scan

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "output"
RULES = "ASYNC210,ASYNC220,ASYNC221,ASYNC222,ASYNC230,ASYNC251"


def write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def command(*args):
    r = subprocess.run(args, capture_output=True, encoding="utf-8")
    if r.returncode not in (0, 1):
        raise RuntimeError(r.stderr)
    return json.loads(r.stdout)


def direct(source):
    tree = ast.parse(source)
    names = {"open": "builtins.open"}
    for n in tree.body:
        if isinstance(n, ast.ImportFrom):
            names.update({a.asname or a.name: n.module + "." + a.name for a in n.names})
    entry = next(n for n in tree.body if getattr(n, "name", None) == "main")
    rules = Policy().blocking
    return {
        n.lineno - 1
        for n in ast.walk(entry)
        if isinstance(n, ast.Call) and names.get(ast.unparse(n.func), ast.unparse(n.func)) in rules
    }


def score(expected, predicted):
    tp = len(expected & predicted)
    return dict(
        tp=tp,
        fp=len(predicted - expected),
        fn=len(expected - predicted),
        precision=round(tp / len(predicted), 4) if predicted else None,
        recall=round(tp / len(expected), 4),
    )


def metrics(rows):
    def points(k):
        return {(row["id"], line) for row in rows for line in row[k]}

    def entries(k):
        return {row["id"] for row in rows if row[k]}

    return {
        k: dict(location=score(points("hits"), points(k)), entry=score(entries("hits"), entries(k)))
        for k in ("direct", "ruff", "context_blind", "static", "verified", "witness")
    }


def bench(base):
    manifest = tomllib.loads((HERE / "manifest.toml").read_text(encoding="utf8"))
    rows = []
    statuses = Counter()
    excluded = 0
    for case in manifest["case"]:
        name = case["id"]
        folder = base / name
        folder.mkdir()
        path = folder / "case.py"
        source = manifest["prelude"] + "\n" + case["source"]
        path.write_text(source, encoding="utf8")
        spec = None
        if "main(n)" in source:
            spec = folder / "inputs.toml"
            spec.write_text('[entry_contract."case:main".n]\ntype="int"\nmin=-5\nmax=5\n')
        # Warm the file cache and solver before comparing equal numbers of runs.
        scan(path, entry=["case:main"], verify=True, contracts_path=spec)
        times = {True: [], False: []}
        reports = {}
        for i in range(5):
            for verify in (bool(i % 2), not i % 2):
                reports[verify] = scan(
                    path,
                    entry=["case:main"],
                    verify=verify,
                    contracts_path=spec if verify else None,
                )
                times[verify].append(reports[verify]["stats"]["elapsed_ms"])
        static, full = reports[False], reports[True]

        def lines(items):
            return sorted({d["location"]["line"] - 1 for d in items})

        witnesses = []
        for d in full["diagnostics"]:
            v = d["verification"]
            statuses[v["status"]] += 1
            if v["status"] == "model_witness":
                witnesses.append(d)
            if v["status"] == "checked_paths_unsat":
                excluded += v["checked_paths"]
        rows.append(
            dict(
                id=name,
                group=case["group"],
                hits=case["hits"],
                direct=sorted(direct(source)),
                context_blind=lines(static["observations"]),
                static=lines(static["diagnostics"]),
                verified=lines(full["diagnostics"]),
                witness=lines(witnesses),
                ruff=[],
                gaps=[g["kind"] for g in static["coverage_gaps"]],
                static_ms=median(times[False]),
                verified_ms=median(times[True]),
            )
        )
    results = command(
        "ruff",
        "check",
        "--isolated",
        "--no-cache",
        "--select",
        RULES,
        "--output-format",
        "json",
        str(base),
    )
    by_id = {row["id"]: row for row in rows}
    for item in results:
        by_id[Path(item["filename"]).parent.name]["ruff"].append(item["location"]["row"] - 1)
    write(OUT / "cases.json", rows)
    return dict(
        cases=len(rows),
        partial=sum(bool(r["gaps"]) for r in rows),
        metrics=metrics(rows),
        verification=statuses,
        excluded_paths=excluded,
        static_ms=round(sum(r["static_ms"] for r in rows), 2),
        verified_ms=round(sum(r["verified_ms"] for r in rows), 2),
    )


def demos():
    folder = ROOT / "examples"
    for name in ("before", "fixed", "dynamic", "eager"):
        report = command("asyncblockcheck", "scan", str(folder / name), "--format", "json")
        write(OUT / f"{name}.json", report)
        if name != "before":
            result = command(
                "asyncblockcheck",
                "compare",
                str(OUT / "before.json"),
                str(OUT / f"{name}.json"),
                "--format",
                "json",
            )
            write(OUT / f"compare-{name}.json", result)
    write(
        OUT / "verification.json",
        command(
            "asyncblockcheck",
            "scan",
            str(folder / "demo.py"),
            "--verify",
            "--contracts",
            str(folder / "contracts.toml"),
            "--format",
            "json",
        ),
    )


def main():
    OUT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        result = bench(Path(folder))
    demos()
    result["env"] = dict(
        os=platform.platform(),
        python=platform.python_version(),
        **{n: version(n) for n in ("asyncblockcheck", "ruff", "z3-solver", "starlette", "anyio")},
    )
    result["replay"] = command(sys.executable, str(ROOT / "tests/replay/test_probe.py"))
    starlette = distribution("starlette").locate_file("starlette")
    r = scan(starlette)
    write(OUT / "starlette.json", r)
    result["starlette"] = dict(
        stats=r["stats"],
        entries=r["entry_status"],
        alerts=len(r["diagnostics"]),
        gaps=Counter(g["kind"] for g in r["coverage_gaps"]),
    )
    # A second, larger package is a robustness check. This is not labeled data.
    anyio = scan(distribution("anyio").locate_file("anyio"))
    write(OUT / "anyio.json", anyio)
    result["anyio"] = dict(
        stats=anyio["stats"],
        coverage=Counter(anyio["entry_status"].values()),
        alerts=len(anyio["diagnostics"]),
        gaps=Counter(g["kind"] for g in anyio["coverage_gaps"]),
    )
    write(OUT / "summary.json", result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
