"""The only executable target is the fixed, repository-owned trusted.py fixture."""

import asyncio
import inspect
import json
import runpy
import threading
from pathlib import Path
from types import SimpleNamespace

from asyncblockcheck.report import scan

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "trusted.py"


def replay():
    d = scan(FIXTURE, verify=True, contracts_path=FIXTURE.with_name("contracts.toml"))[
        "diagnostics"
    ][0]
    assert d["verification"]["status"] == "model_witness"
    inputs = d["verification"]["inputs"]
    assert inputs == {"n": 3}
    hits = []
    loop_thread = threading.get_ident()

    def probe(*args):
        frame = inspect.currentframe().f_back
        hits.append((Path(frame.f_code.co_filename), frame.f_lineno, args, threading.get_ident()))

    entry = runpy.run_path(str(FIXTURE))["main"]
    entry.__globals__["time"] = SimpleNamespace(sleep=probe)
    asyncio.run(entry(**inputs))
    assert d["api"] == "time.sleep" and d["context"] == "LOOP"
    assert hits == [(FIXTURE, d["location"]["line"], (2,), loop_thread)]
    return dict(
        fixture_replay="confirmed", inputs=inputs, location=d["location"], args=[2], thread="LOOP"
    )


def test_t18():
    replay()


if __name__ == "__main__":
    print(json.dumps(replay()))
