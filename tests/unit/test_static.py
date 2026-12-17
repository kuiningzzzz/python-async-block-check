import ast
import json
import pytest
from asyncblockcheck.domain import one, literal, join, UNKNOWN, UNBOUND
from asyncblockcheck.models import bind
from asyncblockcheck.lower import Lower


def apis(report):
    return [o["api"] for o in report["diagnostics"]]


def test_domain():
    x = one(literal(True))
    assert x != one(literal(1))
    assert join({"a": x, "b": x}, {"a": one(UNKNOWN)}, frozenset.union) == {
        "a": x | one(UNKNOWN),
        "b": x | one(UNBOUND),
    }


def test_binding():
    args = ast.parse("def f(a,/,b=1,*,c=False): pass").body[0].args
    assert bind(args, [2], {"c": True}, int) == dict(a=2, b=1, c=True)
    assert bind(args, [], {"a": 1}, int) is None
    assert bind(args, [1, 2, 3], {}, int) is None


def test_cfg():
    code = Lower(
        ast.parse("def f():\n while True:\n  if x: break\n  continue\n return").body[0]
    ).code
    assert all(0 <= i < len(code) for ins in code if ins.op == "Jump" for i in ins.args)
    assert sum(ins.op == "Branch" for ins in code) == 2


def test_t01(analyze):
    r = analyze("""
    import time, io
    def a(): b()
    def b(): io.open("x")
    async def main():
        time.sleep(0)
        a()
    """)
    assert apis(r) == ["io.open", "time.sleep"]
    assert [e["callee"] for e in r["diagnostics"][0]["trace"]] == ["app:a", "app:b", "io.open"]
    assert json.loads(json.dumps(r)) == r


def test_t02(analyze):
    r = analyze(
        """
    from pkg import get as g
    def apply(f,/,*,x=2): f(x)
    async def main(): apply(g(),x=3)
    """,
        extra={
            "pkg/__init__.py": "from .other import get",
            "pkg/other.py": "import time as t\nwait=t.sleep\ndef get(): return wait",
        },
    )
    assert apis(r) == ["time.sleep"]
    assert r["status"] == "complete_within_scope"


def test_t03(analyze):
    r = analyze(
        """
    import requests,time
    def open(path): pass
    async def main():
        wait=time.sleep
        wait=open
        wait(1)
        requests.get("url")
        open("x")
        open=wait
    """,
        extra={"requests.py": "def get(x): pass"},
    )
    assert not apis(r)


def test_t04(analyze):
    r = analyze("""
    import time,requests
    async def main():
        True or open("x")
        False and open("y")
        if False: requests.get("x")
        for i in range(4,0,-1):
            continue
            requests.post("url")
        while True:
            break
            open(1)
        time.sleep(1)
        return
        open(2)
    """)
    assert apis(r) == ["time.sleep"]


def test_t05(analyze):
    r = analyze("""
    import time
    async def main(b,unknown):
        if b: f=time.sleep
        else: f=unknown
        f(1)
    """)
    assert apis(r) == ["time.sleep"]
    assert {g["kind"] for g in r["coverage_gaps"]} == {"unresolved_call"}


def test_t06(analyze):
    src = """
    import time
    def a(b):
        if b: return time.sleep
        return c(b)
    def c(b): return a(b)
    def infinite(): return infinite()
    async def child(x): return x
    async def main(b):
        x=0
        while b: x=child(x)
        a(b)(1)
        infinite()
        open(1)
    """
    r = analyze(src)
    assert apis(r) == ["time.sleep"]
    assert r["stats"]["contexts"] < 10 and r["status"] == "complete_within_scope"
    assert r["diagnostics"] == analyze(src)["diagnostics"]


def test_t07(analyze):
    r = analyze(
        """
    import asyncio,time
    async def child():
        time.sleep(1)
        return open
    async def main():
        c=child()
        task=asyncio.create_task(c)
        f=await task
        f("x")
    async def drop(): child()
    async def direct(): await child()
    """,
        entries=("drop", "main", "direct"),
    )
    assert apis(r) == ["time.sleep", "time.sleep", "builtins.open"]
    assert [d["trace"][0]["kind"] for d in r["diagnostics"]] == ["await", "schedule", "call"]


def test_t08(analyze):
    r = analyze(
        """
    import asyncio,time
    def work(): time.sleep(1)
    async def main():
        await asyncio.to_thread(work)
        await asyncio.to_thread(work())
    async def drop(): asyncio.to_thread(work)
    """,
        entries=("drop", "main"),
    )
    assert [(o["entry"], o["context"]) for o in r["observations"]] == [
        ("app:main", "LOOP"),
        ("app:main", "WORKER"),
    ]


def test_t09(analyze):
    r = analyze(
        """
    import asyncio,time
    async def nested(): open("x")
    def work():
        time.sleep(1)
        asyncio.run(nested())
    async def main():
        loop=asyncio.get_running_loop()
        loop.run_in_executor(None,work)
    async def custom(pool):
        asyncio.get_running_loop().run_in_executor(pool,work)
    """,
        entries=("main", "custom"),
    )
    assert apis(r) == ["builtins.open"]
    assert [e["kind"] for e in r["diagnostics"][0]["trace"]] == ["offload", "run_loop", "call"]
    assert r["coverage_gaps"][0]["kind"] == "unknown_executor"


def test_t10(analyze):
    r = analyze(
        """
    @dec
    async def main():
        变量 = 1; open("x")
    """,
        extra={"bad.py": "("},
    )
    assert r["diagnostics"][0]["location"] == dict(
        file="app.py", line=4, column=13, end_line=4, end_column=22
    )
    assert {g["kind"] for g in r["coverage_gaps"]} == {"parse_error", "decorated_entry"}


@pytest.mark.parametrize("dispatch", ["eager", "deferred"])
def test_t15(analyze, dispatch):
    r = analyze(
        """
    from custom import submit,load
    async def main():
        submit(None,load,1)
        await submit(None,load,2)
        submit(None)
    """,
        policy=f"""
    [[worker_boundary]]
    symbol="custom.submit"
    callback_arg=1
    dispatch="{dispatch}"
    [[blocking]]
    symbol="custom.load"
    message="m"
    hint="h"
    """,
    )
    assert not apis(r)
    assert len(r["observations"]) == (2 if dispatch == "eager" else 1)
    assert r["observations"][0]["trace"][0]["provenance"] == "user_contract"
    assert r["coverage_gaps"][0]["kind"] == "unsupported_model_call"


def test_with_and_unreachable(analyze):
    r = analyze("""
    import time
    def other(): mysterious()
    async def main():
        with open("x"): time.sleep(1)
    """)
    assert apis(r) == ["builtins.open"]
    assert [g["detail"] for g in r["coverage_gaps"]] == ["With"]


def test_payload_growth(analyze):
    r = analyze("""
    import time
    async def child(cb): cb(1)
    def make(cb): return child(cb)
    def relay(cb): return make(cb)
    async def main():
        x=relay(open)
        await x
        relay(time.sleep)
    """)
    assert apis(r) == ["builtins.open", "time.sleep"]


def test_worker_coroutine(analyze):
    r = analyze("""
    import asyncio
    async def child(): open(1)
    async def main():
        c=await asyncio.to_thread(child)
        await c
    """)
    assert apis(r) == ["builtins.open"]
    assert len(r["observations"]) == 1


def test_value_budget(analyze):
    code = (
        "async def main(n):\n    v=0\n"
        + "".join(f"    if n=={i}: v={i}\n" for i in range(1, 68))
        + "    open(v)"
    )
    r = analyze(code)
    assert apis(r) == ["builtins.open"]
    assert "value_budget" in {g["kind"] for g in r["coverage_gaps"]}
