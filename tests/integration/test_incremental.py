import json
import subprocess
import pytest

from asyncblockcheck.report import scan
from asyncblockcheck.compare import compare


def git(root, *args):
    subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    src = tmp_path / "sources"
    src.mkdir()
    (src / "app.py").write_text("""
from middle import alias
from helper import S
async def main(): alias()
async def other(): open("unrelated")
async def method(): S().run()
""")
    (src / "middle.py").write_text("from helper import work as alias")
    (src / "helper.py").write_text("def work(): pass\nclass S:\n    def run(self): pass\n")
    git(tmp_path, "init", "-q")
    git(tmp_path, "add", ".")
    git(tmp_path, "-c", "user.name=Test", "-c", "user.email=t@example.org", "commit", "-m", "base")
    return src


def test_no_changes(repo):
    r = scan(repo, since="HEAD")
    assert r["entries"] == [] and r["stats"]["contexts"] == 0
    assert len(r["incremental"]["skipped_entries"]) == 3
    with pytest.raises(ValueError):
        compare(r, r)


def test_staged_alias(repo):
    helper = repo / "helper.py"
    helper.write_text(helper.read_text().replace("work(): pass", "work(): open(1)"))
    git(repo, "add", "helper.py")
    r = scan(repo, since="HEAD", verify=True)
    assert r["entries"] == ["app:main"]
    assert r["incremental"]["changed_functions"] == ["helper:work"]
    assert r["diagnostics"] == scan(repo, entry=["app:main"], verify=True)["diagnostics"]


def test_changed_method_cli(repo):
    file = repo / "helper.py"
    file.write_text(file.read_text().replace("run(self): pass", "run(self): open(1)"))
    p = subprocess.run(
        [
            "asyncblockcheck",
            "scan",
            repo / "app.py",
            "--src-root",
            repo,
            "--since",
            "HEAD",
            "--format",
            "json",
        ],
        capture_output=True,
    )
    assert p.returncode == 1, p.stderr
    r = json.loads(p.stdout)
    assert r["entries"] == ["app:method"] and r["incremental"]["changed_functions"] == [
        "helper:S.run"
    ]


def test_fallback(repo):
    (repo / "new.py").write_text("async def added(): open(1)")
    r = scan(repo, since="HEAD")
    assert r["incremental"]["fallback"] and len(r["entries"]) == 4


def test_invalid_revision(repo):
    with pytest.raises(ValueError):
        scan(repo, since="missing")
