"""Application-style regressions for v1.1."""

import pytest

from asyncblockcheck.compare import compare
from asyncblockcheck.domain import join, one, literal


def test_mixed_payload_keys(analyze):
    old = {0: one(literal(1)), "label": one(literal("a"))}
    assert join(old, old, frozenset.union) == old
    r = analyze("""
    import time
    async def work(x, *, cb): cb(x)
    async def main(flag):
        while flag:
            await work(1,cb=time.sleep)
    """)
    assert [d["api"] for d in r["diagnostics"]] == ["time.sleep"]


@pytest.mark.parametrize(
    "expr",
    [
        '{"user":open("x")}',
        '(open("x"),1)',
        '{open("x")}',
        'f"{open(1)}"',
        'f"{1:{open(1)}}"',
        "([1][open(1):])",
        '((f:=open)("x"))',
    ],
)
def test_nested_evaluation(analyze, expr):
    r = analyze(f"async def main(): return {expr}", verify=True)
    assert r["diagnostics"][0]["api"] == "builtins.open"
    assert r["diagnostics"][0]["verification"]["status"] == "model_witness"


def test_try_except_finally(analyze):
    r = analyze(
        """
    import time, requests
    async def main():
        try:
            return requests.get("url")
        except Exception:
            time.sleep(2)
        finally:
            open("log")
    """,
        verify=True,
    )
    assert {d["api"] for d in r["diagnostics"]} == {"requests.get", "time.sleep", "builtins.open"}
    assert r["status"] == "partial"
    assert all(d["verification"]["status"] == "inconclusive" for d in r["diagnostics"])


def test_assert_and_mutation(analyze):
    r = analyze(
        """
    async def main():
        a=[2]
        a[-1]+=3
        assert a[0]==5
        open(1)
        assert False
        open(2)
    """,
        verify=True,
    )
    assert len(r["diagnostics"]) == 1
    assert r["diagnostics"][0]["verification"]["status"] == "model_witness"


@pytest.mark.parametrize("statement", ["g(x=1,x=2)", "continue", "break"])
def test_invalid_python_cannot_produce_witness(analyze, statement):
    r = analyze(
        "async def main(): pass",
        extra={"bad.py": f"async def other():\n    {statement}\n    open(1)"},
    )
    assert r["coverage_gaps"][0]["kind"] == "parse_error"


@pytest.mark.parametrize(
    "schedule",
    [
        "asyncio.gather(work())",
        "asyncio.gather(*(work(),))",
        "asyncio.ensure_future(work())",
        "asyncio.shield(work())",
        "asyncio.get_running_loop().create_task(work())",
        "asyncio.get_event_loop().create_task(work())",
    ],
)
def test_eager_scheduling(analyze, schedule):
    r = analyze(
        f"""
    import asyncio,time
    async def work(): time.sleep(1)
    async def main(): {schedule}
    """,
        verify=True,
    )
    assert r["diagnostics"][0]["trace"][0]["kind"] == "schedule"
    assert r["diagnostics"][0]["verification"]["status"] == "inconclusive"
    assert r["status"] == "complete_within_scope"


def test_gather_thread_and_existing_task(analyze):
    r = analyze("""
    import asyncio,time
    def read(): open(1)
    async def child(): time.sleep(1)
    async def main():
        task=asyncio.create_task(child())
        await asyncio.gather(task,asyncio.to_thread(read), return_exceptions=True)
    """)
    assert [(d["context"], d["api"]) for d in r["observations"]] == [
        ("WORKER", "builtins.open"),
        ("LOOP", "time.sleep"),
    ]
    assert r["diagnostics"][0]["trace"][0]["location"]["line"] == 6


def test_executor_mixed_args(analyze):
    r = analyze("""
    import asyncio
    def read(): open(1)
    async def main():
        loop=asyncio.get_running_loop()
        loop.run_in_executor(None,func=read)
    """)
    assert r["observations"][0]["context"] == "WORKER" and not r["coverage_gaps"]


@pytest.mark.parametrize(
    "method", ["read_text()", "read_bytes()", "open()", "write_text('text')", "write_bytes(b'raw')"]
)
def test_path_alias(analyze, method):
    r = analyze(
        f"""
    from pathlib import Path as P
    def get(): return P("folder")/"x"
    async def main(): return get().{method}
    """,
        verify=True,
    )
    assert r["diagnostics"][0]["api"] == "pathlib.Path." + method.split("(")[0]
    assert r["diagnostics"][0]["verification"]["status"] == "model_witness"


def test_dynamic_unpack_keeps_candidate(analyze):
    r = analyze(
        """
    import requests
    async def main():
        kwargs = {"timeout": 1}
        requests.get("https://example.org",**kwargs)
    """,
        verify=True,
    )
    assert r["status"] == "partial"
    assert r["diagnostics"][0]["verification"]["status"] == "inconclusive"


def test_gather_raising_child(analyze):
    r = analyze("""
    import asyncio
    async def fail(): raise ValueError()
    async def main():
        await asyncio.gather(fail())
        open(1)
    """)
    assert not r["diagnostics"]


def test_path_callback_and_shadowing(analyze):
    r = analyze("""
    import asyncio,pathlib
    async def main(obj):
        p=pathlib.Path().joinpath("x")
        await asyncio.to_thread(p.read_text)
        obj.read_text()
    """)
    assert not r["diagnostics"] and len(r["observations"]) == 1
    assert r["observations"][0]["context"] == "WORKER"
    assert r["status"] == "partial"


def test_reject_unrelated_offload_step(analyze):
    before = analyze("def work(): open(1)\nasync def main(): work()")
    after = analyze(
        "import asyncio\ndef work(): open(1)\nasync def main(): await asyncio.to_thread(work)"
    )
    after["observations"][0]["trace"][0]["callee"] = "other:work"
    with pytest.raises(ValueError):
        compare(before, after)
