import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def cli(*args, code=0):
    r = subprocess.run(["asyncblockcheck", *args], capture_output=True, encoding="utf8")
    assert r.returncode == code, (r.stdout, r.stderr)
    return r.stdout


def test_t16(tmp_path):
    for name in ["before", "fixed", "dynamic", "eager"]:
        cli(
            "scan",
            ROOT / "examples" / name,
            "--output",
            tmp_path / name,
            "--format",
            "json",
            code=int(name in ("before", "eager")),
        )

    def compare(a, b, code=0, *extra):
        return json.loads(
            cli("compare", tmp_path / a, tmp_path / b, "--format", "json", *extra, code=code)
        )

    fixed = compare("before", "fixed")
    assert fixed["counts"]["offload_observed"] == 1 and fixed["changes"][0]["offload_trace"]
    assert compare("before", "eager")["counts"]["persistent"] == 1
    assert compare("before", "dynamic", 2, "--require-complete")["counts"]["inconclusive"] == 1
    assert compare("fixed", "before", 1)["counts"]["introduced"] == 1
    for name, body in (
        ("moved", "\n\n    time.sleep(1)"),
        ("twice", "    time.sleep(1)\n    time.sleep(1)"),
        ("gone", "    pass"),
    ):
        (tmp_path / "app.py").write_text(
            "import time\ndef load():\n" + body + "\nasync def fetch(): load()"
        )
        cli(
            "scan",
            tmp_path,
            "--format",
            "json",
            "--output",
            tmp_path / name,
            code=int(name != "gone"),
        )
    assert compare("before", "moved")["counts"]["persistent"] == 1
    assert compare("before", "twice")["counts"]["ambiguous"] == 1
    assert compare("before", "gone")["counts"]["no_longer_reported"] == 1
    bad = json.loads((tmp_path / "before").read_text(encoding="utf8"))
    bad["policy_digest"] = "a" * 64
    (tmp_path / "bad").write_text(json.dumps(bad))
    assert not cli("compare", tmp_path / "bad", tmp_path / "before", code=2)
    (tmp_path / "bad").write_text("{}")
    assert not cli("compare", tmp_path / "bad", tmp_path / "before", code=2)


def test_t17(tmp_path):
    p = tmp_path / "app.py"
    p.write_text("raise RuntimeError()\nasync def main(): open('x')\n@dec\nasync def other(): pass")
    assert "warning AB001" in cli("scan", p, code=1)
    r = json.loads(cli("scan", p, "--require-complete", "--format", "json", code=2))
    assert r["coverage_gaps"][0]["kind"] == "decorated_entry"
    for args in (
        ("--entry", "app:no"),
        ("--static-timeout-ms", "0"),
        ("--contracts", p),
        ("--rules", p),
    ):
        assert not cli("scan", p, *args, code=2)
    p.write_text("async def main():\n" + "    x=1\n" * 2000 + "    open(1)")
    r = json.loads(
        cli("scan", p, "--static-timeout-ms", "1", "--format", "json", "--require-complete", code=2)
    )
    assert r["status"] == "partial" and r["coverage_gaps"][0]["kind"] == "analysis_budget"


def test_verify_cli():
    r = json.loads(
        cli(
            "scan",
            ROOT / "examples/demo.py",
            "--verify",
            "--contracts",
            ROOT / "examples/contracts.toml",
            "--format",
            "json",
            code=1,
        )
    )
    assert [d["verification"]["status"] for d in r["diagnostics"]] == [
        "checked_paths_unsat",
        "model_witness",
        "checked_paths_unsat",
        "model_witness",
    ]


def test_decorated_sarif(tmp_path):
    p = tmp_path / "服务 app.py"
    p.write_text(
        'import time\ndef work(): time.sleep(0.05)\n@router.get("/")\nasync def main(): work()',
        encoding="utf-8",
    )
    assert not cli("scan", p, code=2)
    r = json.loads(
        cli("scan", p, "--format", "sarif", "--include-decorated", "--require-complete", code=2)
    )
    assert r["version"] == "2.1.0"
    run = r["runs"][0]
    assert run["columnKind"] == "unicodeCodePoints" and run["properties"]["coverage"] == "partial"
    assert run["invocations"][0]["toolExecutionNotifications"]
    d = run["results"][0]
    loc = d["locations"][0]["physicalLocation"]
    assert loc["artifactLocation"]["uri"].endswith("%E6%9C%8D%E5%8A%A1%20app.py")
    assert loc["region"]["startLine"] == 2
    assert len(d["codeFlows"][0]["threadFlows"][0]["locations"]) == 2
    assert d["ruleId"] == "AB001"


def test_output_guard(tmp_path):
    source = tmp_path / "source.py"
    source.write_text("async def main(): pass")
    base = tmp_path / "base.json"
    cli("scan", source, "--format", "json", "--output", base)
    original = base.read_bytes()
    assert not cli("compare", base, base, "--output", source, code=2)
    assert not cli("compare", base, base, "--output", base, code=2)
    assert source.read_text() == "async def main(): pass"
    assert base.read_bytes() == original


def test_invalid_file_only(tmp_path):
    p = tmp_path / "broken.py"
    p.write_text("async def main(): foo(x=1,x=2)")
    r = subprocess.run(["asyncblockcheck", "scan", p, "--verify"], capture_output=True)
    assert r.returncode == 2 and not r.stdout and b"broken.py" in r.stderr
