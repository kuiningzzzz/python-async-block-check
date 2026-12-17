import textwrap
import pytest
from asyncblockcheck.report import scan


@pytest.fixture
def analyze(tmp_path):
    def run(source, *, entries=("main",), spec=None, extra=None, policy=None, **kwargs):
        for name, data in {"app.py": source, **(extra or {})}.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(textwrap.dedent(data), encoding="utf-8")
        if policy:
            rules = tmp_path / "extra.toml"
            rules.write_text(textwrap.dedent(policy), encoding="utf-8")
            kwargs["rules"] = rules
        if spec:
            path = tmp_path / "spec.toml"
            path.write_text(textwrap.dedent(spec), encoding="utf-8")
            kwargs.update(contracts_path=path, verify=True)
        return scan(tmp_path, entry=["app:" + n for n in entries], **kwargs)

    return run
